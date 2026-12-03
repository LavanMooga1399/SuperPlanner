"""Shared M10 service helpers: numbering, document renditions (M10-DESIGN 3 `doc_renditions`), QA notifications,
outbox events, the DHR touch hooks' context binding and duty-run enqueueing."""

from __future__ import annotations

import hashlib
import os
import weakref
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...db.models import new_id, utcnow
from ...db.ownership import current_owner
from ...errors import ApiError
from ..db_models_m10 import DocRenditionRow

INLINE_MAX = 5 * 1024 * 1024
RENDERER_VERSION = "sp-pdf/1"
MEDIA = {"pdf": "application/pdf", "json": "application/json", "zip": "application/zip", "zpl": "text/plain",
         "csv": "text/csv", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "svg": "image/svg+xml"}

_CTX: "weakref.WeakKeyDictionary[Any, Any]" = weakref.WeakKeyDictionary()


def bind_ctx(ctx: Any) -> None:
    """Called by `AppContext`: services reached from a bare session (hooks) find the app's jobs here."""
    try:
        _CTX[ctx.db.engine] = ctx
    except (AttributeError, TypeError):          # pragma: no cover
        pass


def ctx_of(s: Session) -> Any | None:
    try:
        return _CTX.get(s.get_bind())
    except (TypeError, Exception):               # noqa: BLE001
        return None


def number(s: Session, kind: str, model: Any) -> str:
    from .qa_common import next_number

    return next_number(s, kind, model)


def aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def store_rendition(s: Session, ctx_settings: Any, *, entity_type: str, entity_id: str, entity_version: int,
                    kind: str, filename: str, data: bytes, actor: str, meta: dict[str, Any] | None = None
                    ) -> DocRenditionRow:
    """Append one rendition: inline up to 5 MB, else a file under `ARCHIVE_DIR/<owner>/renditions/` (residency:
    the archive must be in the organisation's region, 409 `RESIDENCY_ARCHIVE`)."""
    sha = hashlib.sha256(data).hexdigest()
    path = None
    inline: bytes | None = data
    if len(data) > INLINE_MAX:
        arch = getattr(ctx_settings, "archive_dir", None)
        if not arch:
            raise ApiError(503, "ARCHIVE_DIR_REQUIRED", "Documents above 5 MB are written to ARCHIVE_DIR; it is not "
                           "configured.", {})
        from ....orgs.residency import check_archive, org_region

        check_archive(ctx_settings, org_region(ctx_of(s), s))
        owner = current_owner() if isinstance(current_owner(), str) else "system"
        d = Path(arch) / str(owner) / "renditions"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{sha}-{filename}"
        p.write_bytes(data)
        path, inline = str(p), None
    r = DocRenditionRow(id=new_id("rnd_"), entity_type=entity_type, entity_id=entity_id,
                        entity_version=entity_version, kind=kind, filename=filename[:200], sha256=sha, size=len(data),
                        data=inline, file_path=path, renderer_version=RENDERER_VERSION, meta=meta or {},
                        created_by=actor, created_at=utcnow())
    s.add(r)
    s.flush()
    return r


def rendition_bytes(r: DocRenditionRow) -> bytes:
    if r.data is not None:
        return bytes(r.data)
    if r.file_path and os.path.exists(r.file_path):
        return Path(r.file_path).read_bytes()
    raise ApiError(410, "RENDITION_GONE", "The stored document file is missing from the archive.", {"id": r.id})


def rendition_ref(r: DocRenditionRow | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {"id": r.id, "kind": r.kind, "filename": r.filename, "sha256": r.sha256, "size": r.size,
            "renderer_version": r.renderer_version, "created_at": r.created_at,
            "warnings": list((r.meta or {}).get("warnings", []))}


def renditions_of(s: Session, entity_type: str, entity_id: str) -> list[DocRenditionRow]:
    return list(s.execute(select(DocRenditionRow).where(DocRenditionRow.entity_type == entity_type,
                                                        DocRenditionRow.entity_id == entity_id)
                          .order_by(DocRenditionRow.created_at, DocRenditionRow.id)).scalars())


def notify(s: Session, kind: str, title: str, body: str, link: str, severity: str = "warning") -> None:
    from ..db_models_m4 import MfgNotificationRow

    owner = current_owner()
    s.add(MfgNotificationRow(id=new_id("ntf_"), owner_id=owner if isinstance(owner, str) else None, kind=kind[:32],
                             severity=severity, title=title[:200], body=body[:1000], link=link[:200],
                             trigger_id=None, created_at=utcnow()))


def emit(s: Session, event: str, payload: dict[str, Any], key: str) -> None:
    from ....integration import outbox

    if outbox.enabled(s):
        outbox.emit(s, event, payload, key)


def start_run(s: Session, kind: str, params: dict[str, Any], ctx: Any = None) -> str | None:
    """A duty run of an M10 job kind in the caller's transaction (None when no app context is bound)."""
    from ....integration.jobs import new_run

    ctx = ctx or ctx_of(s)
    owner = current_owner()
    if ctx is None or not isinstance(owner, str):
        return None
    rid, _job = new_run(s, ctx, kind, owner, params)
    return rid


def file_out(data: bytes, filename: str, kind: str) -> tuple[bytes, str, str]:
    return data, filename, MEDIA.get(kind, "application/octet-stream")


__all__ = ["RENDERER_VERSION", "aware", "bind_ctx", "ctx_of", "emit", "file_out", "notify", "number",
           "rendition_bytes", "rendition_ref", "renditions_of", "start_run", "store_rendition"]
