"""M10-DESIGN 11 dashboard tiles: `dhr_queue` (records awaiting review, oldest age) and `label_recon_open` (printed or
blocked label jobs not yet reconciled). Present when the plant has M10 records."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select

from ..db_models_m10 import DhrRecordRow, LblPrintJobRow

M10_TILE_NAMES = ("dhr_queue", "label_recon_open")


def tiles(s: Any, today: date) -> dict[str, Any]:
    out: dict[str, Any] = {}
    q = select(func.count(), func.min(DhrRecordRow.assembled_at)).where(
        DhrRecordRow.status.in_(("assembled", "in_review")))
    n, oldest = s.execute(q).one()
    any_dhr = s.execute(select(DhrRecordRow.id).limit(1)).first() is not None
    if any_dhr:
        age = None
        if oldest is not None:
            o = oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)
            age = round((datetime.now(UTC) - o).total_seconds() / 86400, 1)
        out["dhr_queue"] = {"value": int(n or 0), "unit": "count",
                            "status": "ok" if not n else ("watch" if (age or 0) < 2 else "alert"),
                            "details": {"oldest_age_days": age},
                            "drill": [{"label": "eDHR review queue", "path": "/mfg/dhr"}]}
    jobs = s.execute(select(LblPrintJobRow.status, func.count()).where(
        LblPrintJobRow.status.in_(("printed", "blocked"))).group_by(LblPrintJobRow.status)).all()
    any_job = s.execute(select(LblPrintJobRow.id).limit(1)).first() is not None
    if any_job:
        by = {k: int(v) for k, v in jobs}
        total = sum(by.values())
        out["label_recon_open"] = {"value": total, "unit": "count",
                                   "status": "alert" if by.get("blocked") else ("watch" if total else "ok"),
                                   "details": {"printed": by.get("printed", 0), "blocked": by.get("blocked", 0)},
                                   "drill": [{"label": "Label jobs", "path": "/mfg/labels/jobs"}]}
    return out
