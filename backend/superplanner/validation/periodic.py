"""Periodic review data (M10-DESIGN 8): audit chain verification, signature lockouts, access by role, failed jobs,
configuration drift against the previous package baseline, overdue CAPA. Caller in owner scope."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text


def gather(s: Any, *, since_days: int = 365, prev_baseline: dict[str, Any] | None = None,
           baseline: dict[str, Any] | None = None) -> dict[str, Any]:
    from ..api.db.ownership import current_owner
    from ..api.mfg.db_models_m5 import MaintenanceRunRow
    from ..api.mfg.db_models_m7 import QaCapaRow
    from .baseline import diff

    owner = current_owner()
    since = datetime.now(UTC) - timedelta(days=since_days)
    out: dict[str, Any] = {"since": since.date().isoformat(), "owner": owner}
    try:
        from ..api.audit_chain import verify
        from ..api.db.ownership import system_scope

        with system_scope():
            r = verify(s, owner if isinstance(owner, str) else None)
        out["audit_verify"] = {"ok": r["ok"], "checked": r["checked"], "first_broken_id": r.get("first_broken_id")}
    except Exception as exc:                              # noqa: BLE001 - reported, not fatal
        out["audit_verify"] = {"ok": None, "detail": f"{exc.__class__.__name__}"}
    try:
        with s.begin_nested():
            rows = s.execute(text("SELECT count(*) FROM users WHERE esig_locked_until IS NOT NULL "
                                  "AND esig_locked_until > now() - interval '365 days'")).scalar()
        out["signature_lockouts"] = int(rows or 0)
    except Exception:                                     # noqa: BLE001
        out["signature_lockouts"] = None
    try:
        from ..api.mfg.db_models_m2 import MfgPlantMemberRow

        acc: dict[str, int] = {}
        for m in s.execute(select(MfgPlantMemberRow)).scalars():
            for r in getattr(m, "roles", None) or []:
                acc[r] = acc.get(r, 0) + 1
        out["access_by_role"] = dict(sorted(acc.items()))
    except Exception:                                     # noqa: BLE001
        out["access_by_role"] = {}
    out["failed_jobs"] = int(s.execute(select(func.count()).select_from(MaintenanceRunRow).where(
        MaintenanceRunRow.owner_scope_id == owner, MaintenanceRunRow.status == "failed",
        MaintenanceRunRow.created_at >= since)).scalar() or 0)
    out["overdue_capa"] = int(s.execute(select(func.count()).select_from(QaCapaRow).where(
        QaCapaRow.due_on < date.today(), QaCapaRow.status.notin_(("closed", "cancelled", "effective")))).scalar() or 0)
    out["config_drift"] = diff(prev_baseline, baseline) if prev_baseline is not None and baseline is not None else []
    return out
