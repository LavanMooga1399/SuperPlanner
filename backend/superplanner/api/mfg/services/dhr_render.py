"""M10 rendering glue (5): database records -> `render.layouts` -> deterministic PDF/A bytes.

The record time (decision, else assembly) is the PDF CreationDate and the "generated" footer time, so rendering
the same record twice gives byte-identical files (M10-RND-01).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ....render import layouts as LAY
from ....render import pdf as PDF
from ..db_models_m10 import DhrRecordRow


def langs_of(s: Session) -> list[str]:
    """Plant language set: attribute `languages` (list), else the plant locale's language plus English."""
    from .m2util import plant

    p = plant(s)
    a = p.attributes or {}
    if isinstance(a.get("languages"), list) and a["languages"]:
        return [str(x) for x in a["languages"]]
    loc = (p.locale or "en")[:2]
    return sorted({"en", loc})


def paper_of(s: Session) -> str:
    from .qa_common import settings_of

    return getattr(settings_of(s), "paper", "letter") or "letter"


def render_kind(s: Session, kind: str, rec: dict[str, Any], *, number: str, version: int | None,
                content_sha256: str, at: datetime, title: str | None = None) -> tuple[bytes, list[dict[str, str]]]:
    from .esig import _local
    from .m2util import plant
    from .m10common import aware

    at = aware(at)
    d = LAY.build(kind, rec, plant=plant(s).name, number=number, version=version, content_sha256=content_sha256,
                  created_at=at, generated_at_local=_local(s, at), langs=langs_of(s), paper=paper_of(s),
                  title=title)
    return PDF.render(d)


def render_pdf(s: Session, r: DhrRecordRow) -> tuple[bytes, list[dict[str, str]]]:
    from .dhr import record

    rec = record(s, r, releasable_check=False)
    return render_kind(s, "dhr", rec, number=r.number, version=r.version, content_sha256=r.content_sha256,
                       at=r.released_at or r.assembled_at)
