"""Plant template export / apply (M10-DESIGN 9.4, `manage.py plant-template`).

Export (source plant, owner scope): plant settings (no name, no Part 11 mode), member roles by email, signature
policies, QA settings incl. defect codes, number series prefixes, approved label templates, approved sampling schemes
and inspection plans (item by part number); printers and master data are excluded (master data moves with the M5
`superplanner.v1` export or the M8 SAP adapter).

Apply (target plant, owner scope): settings / roles / policies are applied and audited with the reason; label
templates, schemes and plans are created as `draft` (approvals are never carried over); Part 11 mode is left
unchanged (off in a new plant until the target owner signs it on). Plans whose item is missing are skipped and
listed.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...db.models import new_id, utcnow
from .common import audit

FORMAT = "superplanner.plant-template.v1"
SETTINGS = ("utc_offset", "time_zone", "planning_horizon_days", "currency", "mrp_workdays", "mrp_day_minutes",
            "mrp_defer_tolerance_days", "mrp_release_window_days", "over_receipt_pct", "aps_freeze_hours",
            "aps_horizon_days", "aps_overtime_policy", "replan_policy", "replan_debounce_minutes",
            "overrun_tolerance_pct", "adherence_tolerance_minutes", "assistant_enabled", "assistant_allow_whatif",
            "dashboard_thresholds", "qa_settings", "planning_settings")
_LBL = ("code", "name", "level", "width_mm", "height_mm", "dpi", "languages", "elements")
_SCH = ("code", "name", "kind", "fixed_n", "percent", "table", "switching", "note")
_PLAN = ("number", "name", "scope", "operation_seq", "customer", "inspection_level", "aql", "note")
_CHAR = ("seq", "code", "name", "kind", "severity", "unit", "nominal", "lsl", "usl", "method", "equipment_class",
         "sample_override", "destructive")


def _latest(rows: list[Any], key: str) -> list[Any]:
    out: dict[Any, Any] = {}
    for r in rows:
        k = getattr(r, key)
        if k not in out or r.version > out[k].version:
            out[k] = r
    return [out[k] for k in sorted(out)]


def export(s: Session) -> dict[str, Any]:
    from ...auth.models import UserRow
    from ...db.ownership import system_scope
    from ..db_models import MfgItemRow, MfgPlantRow
    from ..db_models_m2 import MfgNumberSeriesRow, MfgPlantMemberRow
    from ..db_models_m7 import EsigPolicyRow, QaCharacteristicRow, QaInspectionPlanRow, QaSamplingSchemeRow
    from ..db_models_m10 import LblTemplateRow

    p = s.execute(select(MfgPlantRow)).scalars().first()
    settings = {f: getattr(p, f, None) for f in SETTINGS} if p is not None else {}
    members = list(s.execute(select(MfgPlantMemberRow).where(MfgPlantMemberRow.active.is_(True))).scalars())
    with system_scope():
        emails = {u.id: u.email for u in s.execute(select(UserRow).where(
            UserRow.id.in_([m.user_id for m in members] or [""]))).scalars()}
    roles = {emails[m.user_id]: sorted(m.roles or []) for m in members if m.user_id in emails}
    pols = [{"record_type": r.record_type, "action": r.action, "steps": r.steps, "auth": r.auth,
             "distinct_signers": r.distinct_signers, "exclude_author": r.exclude_author}
            for r in s.execute(select(EsigPolicyRow).order_by(EsigPolicyRow.record_type, EsigPolicyRow.action))
            .scalars()]
    series = {r.kind: r.prefix for r in s.execute(select(MfgNumberSeriesRow).order_by(MfgNumberSeriesRow.kind))
              .scalars()}
    lbl = [{f: getattr(r, f) for f in _LBL} for r in _latest(list(s.execute(select(LblTemplateRow).where(
        LblTemplateRow.status == "approved")).scalars()), "code")]
    schemes = {r.id: r for r in s.execute(select(QaSamplingSchemeRow).where(
        QaSamplingSchemeRow.status == "approved").order_by(QaSamplingSchemeRow.code)).scalars()}
    plans = []
    for pl in _latest(list(s.execute(select(QaInspectionPlanRow).where(
            QaInspectionPlanRow.status == "approved")).scalars()), "number"):
        if pl.scheme_id not in schemes:
            continue
        item = s.get(MfgItemRow, pl.item_id)
        chars = s.execute(select(QaCharacteristicRow).where(QaCharacteristicRow.plan_id == pl.id)
                          .order_by(QaCharacteristicRow.seq)).scalars()
        plans.append({**{f: getattr(pl, f) for f in _PLAN}, "item_part_number": item.part_number if item else None,
                      "scheme_code": schemes[pl.scheme_id].code,
                      "characteristics": [{f: getattr(c, f) for f in _CHAR} for c in chars]})
    return {"format": FORMAT, "source_plant": p.name if p is not None else None, "settings": settings,
            "roles": dict(sorted(roles.items())), "esig_policies": pols, "number_series": series,
            "label_templates": lbl, "sampling_schemes": [{f: getattr(r, f) for f in _SCH} for r in schemes.values()],
            "inspection_plans": plans}


def apply(s: Session, t: dict[str, Any], *, reason: str, actor: str) -> dict[str, Any]:
    """Apply template `t` to the bound plant (row must exist); returns a summary."""
    from ...auth.models import UserRow
    from ...db.ownership import current_owner, system_scope
    from ...errors import ApiError
    from .. import repo
    from ..db_models import MfgItemRow
    from ..db_models_m2 import MfgNumberSeriesRow, MfgPlantMemberRow
    from ..db_models_m7 import EsigPolicyRow, QaCharacteristicRow, QaInspectionPlanRow, QaSamplingSchemeRow
    from ..db_models_m10 import LblTemplateRow

    if t.get("format") != FORMAT:
        raise ApiError(422, "VALIDATION_ERROR", f"Not a plant template ({FORMAT}).", {"format": t.get("format")})
    if not reason.strip():
        raise ApiError(422, "REASON_REQUIRED", "Applying a plant template needs a reason.", {})
    now, owner = utcnow(), current_owner()
    p = repo.lock_plant(s)
    before = {f: getattr(p, f, None) for f in SETTINGS}
    for f, v in (t.get("settings") or {}).items():
        if f in SETTINGS and hasattr(p, f):
            setattr(p, f, v)
    p.row_version = (p.row_version or 0) + 1
    audit(s, "plant", p.id, "template_apply", {"source": t.get("source_plant"),
                                               "settings": sorted((t.get("settings") or {}).keys())},
          before=before, after={f: getattr(p, f, None) for f in SETTINGS}, reason=reason)
    out: dict[str, Any] = {"settings": len(t.get("settings") or {}), "roles": 0, "roles_skipped": [],
                           "policies": 0, "number_series": 0, "label_templates": 0, "sampling_schemes": 0,
                           "inspection_plans": 0, "plans_skipped": [], "part11_mode": bool(p.part11_mode)}
    roles = t.get("roles") or {}
    with system_scope():
        users = {u.email: u.id for u in s.execute(select(UserRow).where(
            UserRow.email.in_(list(roles) or [""]))).scalars()}
    for email, rs in roles.items():
        uid = users.get(email)
        if uid is None or uid == owner:
            out["roles_skipped"].append(email)
            continue
        m = s.execute(select(MfgPlantMemberRow).where(MfgPlantMemberRow.user_id == uid)).scalars().first()
        if m is None:
            m = MfgPlantMemberRow(id=new_id("mbr_"), user_id=uid, roles=list(rs), active=True, invited_by=actor,
                                  row_version=1, created_at=now, updated_at=now)
            s.add(m)
            s.flush()
        else:
            m.roles, m.active = list(rs), True
            m.row_version += 1
            m.updated_at = now
        audit(s, "plant_member", m.id, "template_roles", {"email": email, "roles": list(rs)}, reason=reason)
        out["roles"] += 1
    for pol in t.get("esig_policies") or []:
        r = s.execute(select(EsigPolicyRow).where(EsigPolicyRow.record_type == pol["record_type"],
                                                  EsigPolicyRow.action == pol["action"])).scalars().first()
        vals = {k: pol[k] for k in ("steps", "auth", "distinct_signers", "exclude_author")}
        if r is None:
            r = EsigPolicyRow(id=new_id("esp_"), record_type=pol["record_type"], action=pol["action"], version=1,
                              row_version=1, created_at=now, updated_at=now, **vals)
            s.add(r)
        else:
            for k, v in vals.items():
                setattr(r, k, v)
            r.version += 1
            r.row_version += 1
            r.updated_at = now
        s.flush()
        audit(s, "esig_policy", r.id, "template_apply", {"key": f"{r.record_type}.{r.action}", **vals},
              reason=reason)
        out["policies"] += 1
    for kind, prefix in (t.get("number_series") or {}).items():
        r = s.execute(select(MfgNumberSeriesRow).where(MfgNumberSeriesRow.kind == kind)).scalars().first()
        if r is None:
            s.add(MfgNumberSeriesRow(id=new_id("nsr_"), kind=kind, prefix=prefix, next_value=1))
        else:
            r.prefix = prefix
        out["number_series"] += 1
    for lt in t.get("label_templates") or []:
        cur = s.execute(select(LblTemplateRow.version).where(LblTemplateRow.code == lt["code"])
                        .order_by(LblTemplateRow.version.desc()).limit(1)).scalar()
        r = LblTemplateRow(id=new_id("lbt_"), version=(cur or 0) + 1, status="draft", eco_id=None, approved_at=None,
                           supersedes_id=None, row_version=1, created_at=now, updated_at=now,
                           **{f: lt[f] for f in _LBL})
        s.add(r)
        s.flush()
        audit(s, "label_template", r.id, "import", {"code": r.code, "version": r.version}, reason=reason)
        out["label_templates"] += 1
    scheme_ids: dict[str, str] = {}
    for sc in t.get("sampling_schemes") or []:
        ex = s.execute(select(QaSamplingSchemeRow).where(QaSamplingSchemeRow.code == sc["code"])).scalars().first()
        if ex is not None:
            scheme_ids[sc["code"]] = ex.id
            continue
        r = QaSamplingSchemeRow(id=new_id("ssc_"), status="draft", approved_at=None, author_id=actor,
                                row_version=1, created_at=now, updated_at=now, **{f: sc[f] for f in _SCH})
        s.add(r)
        s.flush()
        audit(s, "sampling_scheme", r.id, "import", {"code": r.code}, reason=reason)
        scheme_ids[sc["code"]] = r.id
        out["sampling_schemes"] += 1
    for pl in t.get("inspection_plans") or []:
        item = s.execute(select(MfgItemRow).where(MfgItemRow.part_number == pl.get("item_part_number"))
                         ).scalars().first()
        sid = scheme_ids.get(pl.get("scheme_code"))
        if item is None or sid is None:
            out["plans_skipped"].append({"number": pl["number"], "item": pl.get("item_part_number")})
            continue
        cur = s.execute(select(QaInspectionPlanRow.version).where(QaInspectionPlanRow.number == pl["number"])
                        .order_by(QaInspectionPlanRow.version.desc()).limit(1)).scalar()
        r = QaInspectionPlanRow(id=new_id("ipl_"), version=(cur or 0) + 1, item_id=item.id, supplier_id=None,
                                scheme_id=sid, status="draft", effective_from=None, supersedes_id=None,
                                approved_at=None, author_id=actor, row_version=1, created_at=now, updated_at=now,
                                **{f: pl[f] for f in _PLAN})
        s.add(r)
        s.flush()
        for c in pl.get("characteristics") or []:
            s.add(QaCharacteristicRow(id=new_id("ich_"), plan_id=r.id, owner_id=r.owner_id,
                                      **{f: c[f] for f in _CHAR}))
        s.flush()
        audit(s, "inspection_plan", r.id, "import", {"number": r.number, "version": r.version}, reason=reason)
        out["inspection_plans"] += 1
    return out
