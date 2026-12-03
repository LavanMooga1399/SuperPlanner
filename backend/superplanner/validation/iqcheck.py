"""Installation qualification check (M10-DESIGN 8): facts of the running installation -> pass / fail / warn table.

`gather` reads the facts (database, settings, file system); `evaluate` is pure (tests feed facts directly).
"""
from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from typing import Any

MAX_SKEW_MS = 2000.0


def _c(code: str, label: str, ok: bool | None, detail: str = "", observed: Any = None, expected: Any = None,
       warn: bool = False) -> dict[str, Any]:
    status = "skip" if ok is None else ("pass" if ok else ("warn" if warn else "fail"))
    return {"code": code, "label": label, "status": status, "detail": detail, "observed": observed,
            "expected": expected}


def evaluate(f: dict[str, Any]) -> list[dict[str, Any]]:
    out = [
        _c("app_version", "Application version recorded", bool(f.get("app_version")), observed=f.get("app_version")),
        _c("git_sha", "Source revision recorded", bool(f.get("git_sha")), observed=f.get("git_sha"), warn=True),
        _c("image_digest", "Container image digest", bool(f.get("image_digest")) if f.get("containerised") else None,
           observed=f.get("image_digest"), warn=True),
        _c("migration_head", "Database schema at the release head", f.get("migration") == f.get("migration_head"),
           observed=f.get("migration"), expected=f.get("migration_head")),
        _c("db_roles", "Application database role is not a superuser (DEPLOY 2)", not f.get("db_superuser"),
           observed="superuser" if f.get("db_superuser") else "least privilege", warn=True),
        _c("db_tls", "TLS to the database", f.get("db_tls"), observed=f.get("db_tls"), warn=True),
        _c("clock_skew", "Application / database clock skew", f.get("clock_skew_ms") is not None and
           abs(float(f["clock_skew_ms"])) <= MAX_SKEW_MS, observed=f.get("clock_skew_ms"),
           expected=f"<= {MAX_SKEW_MS:.0f} ms"),
        _c("secrets_key", "SECRETS_KEY configured", bool(f.get("secrets_key"))),
        _c("archive_dir", "ARCHIVE_DIR writable", f.get("archive_writable"), observed=f.get("archive_dir")),
        _c("residency", "Data residency of declared endpoints", f.get("residency_ok"),
           observed=f.get("residency_mismatches"), expected=[]),
        _c("backups", "Backups declared", bool(f.get("backups_declared")), warn=True,
           detail="SP_REGION_ENDPOINTS.backup or BACKUP_DECLARED"),
        _c("readiness", "Database reachable (readiness)", bool(f.get("db_ok"))),
        _c("policies", "Signature policies seeded (Part 11 plants)", (f.get("policies", 0) > 0)
           if f.get("part11") else None, observed=f.get("policies")),
    ]
    return out


def result(plant: str, checks: list[dict[str, Any]], at: datetime | None = None) -> dict[str, Any]:
    return {"plant": plant, "at": at or datetime.now(UTC), "ok": not any(c["status"] == "fail" for c in checks),
            "checks": checks}


def _writable(path: str | None) -> bool | None:
    if not path:
        return False
    try:
        os.makedirs(path, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".iq-", delete=True) as fh:
            fh.write(b"iq")
        return True
    except OSError:
        return False


def gather(ctx: Any, s: Any) -> dict[str, Any]:
    """Facts of the bound plant (caller in owner scope, read session)."""
    from sqlalchemy import func, select, text

    from .. import __version__ as app_version  # type: ignore[attr-defined]
    from .. import migrate
    from ..api.mfg.db_models import MfgPlantRow
    from ..api.mfg.db_models_m7 import EsigPolicyRow
    from ..orgs.residency import readiness
    from .baseline import git_sha

    st = ctx.settings
    f: dict[str, Any] = {"app_version": app_version, "git_sha": git_sha() or os.environ.get("GIT_SHA"),
                         "image_digest": os.environ.get("IMAGE_DIGEST"),
                         "containerised": os.path.exists("/.dockerenv"),
                         "migration_head": migrate.HEAD}
    try:
        f["migration"] = s.execute(text("SELECT version_num FROM alembic_version")).scalar()
        f["db_ok"] = True
        f["db_superuser"] = bool(s.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
                                 .scalar())
        with s.begin_nested():
            f["db_tls"] = s.execute(text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).scalar()
    except Exception:                                     # noqa: BLE001 - reported as failed checks
        f["db_ok"] = False
    try:
        from ..api.mfg.services.esig import measure_skew

        f["clock_skew_ms"] = round(measure_skew(ctx, force=True)[0], 1)
    except Exception:                                     # noqa: BLE001
        f["clock_skew_ms"] = None
    f["secrets_key"] = bool(getattr(st, "secrets_keys", None))
    f["archive_dir"] = getattr(st, "archive_dir", None)
    f["archive_writable"] = _writable(f["archive_dir"])
    res = readiness(st)
    f["residency_ok"], f["residency_mismatches"] = res["ok"], res["mismatches"]
    f["backups_declared"] = bool((getattr(st, "sp_region_endpoints", None) or {}).get("backup") or
                                 os.environ.get("BACKUP_DECLARED"))
    f["part11"] = bool(s.execute(select(MfgPlantRow.part11_mode)).scalar() or False)
    f["policies"] = int(s.execute(select(func.count()).select_from(EsigPolicyRow)).scalar() or 0)
    return f
