"""Admin CLI (PHASE2B 4.9): `python -m superplanner.manage <command>`.

    create-user --email E [--name N] --password-stdin     prints the new user id
    set-password --email E --password-stdin               also revokes the user's sessions
    disable-user --email E / enable-user --email E        disable also revokes the user's sessions
    reassign-owner --from usr_local --to-email E [--dry-run]
                                                          moves every owned row (one transaction); prints counts
    list-users
    prune                                                 expired sessions, stale rate-limit buckets, terminal
                                                          jobs older than JOB_RETENTION_DAYS, stale worker rows
    load-sample [--sample kavach] [--email E] [--replace]
                                                          load a manufacturing sample dataset (default kavach) for
                                                          the user E (default: the local user); same path and audit
                                                          event as POST /api/v1/mfg/samples/{id}/load

    trace-backfill [--owner ID]                           M5: rebuild genealogy edges from the ledger and serials
                                                          (idempotent; every plant by default)
    audit-verify [--owner ID]                             M5: check the audit hash chains; exit 1 on a broken link
    part11-export --owner ID --from D --to D [--types T]  M7: Part 11 export zip into ARCHIVE_DIR
    archive --before YYYY-MM-DD [--classes a,b] [--owner ID] [--purge]
                                                          M5: export to ARCHIVE_DIR (JSONL.gz + manifest); --purge
                                                          deletes only the purgeable classes afterwards
    create-org --name N --slug S --admin-email E          M5: create an organisation (ORG_SELF_SERVICE=false: the
                                                          only way); E becomes its org admin
    convert-plant --from-user EMAIL --org SLUG --code C [--name N] [--dry-run]
                                                          M5: move a personal plant into an organisation
    trace-matrix [--junit FILE ...] [--out DIR] [--register FILE]
                                                          M8: requirement x test matrix (CSV/HTML/JSON; no DB);
                                                          exit 1 when a high-risk requirement has no test
    config-baseline --plant CODE|OWNER_ID [--label L]     M8: store a configuration baseline (prints id, sha256)
    iq-check --plant CODE [--json]                        M10: installation qualification check; exit 1 on a fail
    validation-package --plant CODE [--kind full|iq|oq|pq|periodic] [--junit FILE] [--out DIR]
                                                          M10: build a validation package zip (stored in the plant)
    record-evidence --plant CODE --kind K --title T --file F.json [--provisional]
                                                          M10: store an HA drill / load report as evidence
    plant-template export --plant CODE --out FILE         M10: plant template JSON (settings, roles, policies, ...)
    plant-template apply --plant CODE --file FILE --reason R
                                                          M10: apply a template (documents as draft; Part 11 off)
    load-seed --replace-all-data --yes [--profile bd|small] [--email E] [--seed N] [--force]
                                                          M8: BD-like load-test data (scripts/load/README.md);
                                                          refused in Part 11 mode, and with postings unless --force

Uses `DATABASE_URL` (or `--url`) and runs in system scope. Like the API it refuses to run unless the schema is at
head (`migrate.ensure_schema`; AUTO_MIGRATE=true upgrades first). Exit codes: 0 ok, 1 command error (unknown user, weak password, email
taken), 2 configuration error, 3 schema error.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, TextIO

import sqlalchemy as sa
from sqlalchemy import func, select, text, update

from . import migrate
from .api.auth import passwords
from .api.auth import sessions as sess
from .api.auth.maintenance import prune_auth_tables
from .api.auth.models import UserRow
from .api.auth.schemas import EMAIL_RE, MAX_EMAIL, normalize_email
from .api.config import ConfigError, Settings
from .api.db import Database, load_all_models, new_id
from .api.db.ownership import system_scope


class CommandError(RuntimeError):
    """A user-facing failure (exit code 1)."""


def owned_tables() -> list[sa.Table]:
    """Every table with an `owner_id` column (problems, solver_runs, schedules, finance_plans, finance_runs,
    finance_results, jobs)."""
    md = load_all_models()
    return [t for t in md.sorted_tables if "owner_id" in t.c]


def _read_password(stdin: TextIO) -> str:
    line = stdin.readline()
    pw = line.rstrip("\r\n")
    if not pw:
        raise CommandError("no password on stdin (use --password-stdin and pipe one line)")
    return pw


def _email(raw: str) -> str:
    email = normalize_email(raw)
    if len(email) > MAX_EMAIL or not EMAIL_RE.match(email):
        raise CommandError(f"not a valid email address: {raw!r}")
    return email


def _user_by_email(s: Any, email: str) -> UserRow:
    u = s.scalar(select(UserRow).where(UserRow.email == _email(email)))
    if u is None:
        raise CommandError(f"no user with email {_email(email)!r}")
    return u


def _checked_hash(password: str, email: str | None, settings: Settings) -> str:
    reasons = passwords.policy_reasons(password, email)
    if reasons:
        raise CommandError(f"weak password: {', '.join(reasons)}")
    return passwords.hash_password(password, settings.password_hash_profile)


def cmd_create_user(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO, stdin: TextIO) -> None:
    email = _email(args.email)
    pw_hash = _checked_hash(_read_password(stdin), email, settings)
    now = datetime.now(UTC)
    with db.write() as s:
        if s.scalar(select(UserRow.id).where(UserRow.email == email)) is not None:
            raise CommandError(f"a user with email {email!r} already exists")
        uid = new_id("usr_")
        s.add(UserRow(id=uid, email=email, display_name=(args.name or None), password_hash=pw_hash,
                      is_local=False, disabled=False, created_at=now, updated_at=now, password_changed_at=now))
    print(uid, file=out)


def cmd_set_password(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO,
                     stdin: TextIO) -> None:
    email = _email(args.email)
    pw_hash = _checked_hash(_read_password(stdin), email, settings)
    now = datetime.now(UTC)
    with db.write() as s:
        u = _user_by_email(s, email)
        if u.is_local:
            raise CommandError("the local user cannot have a password")
        u.password_hash, u.password_changed_at, u.updated_at = pw_hash, now, now
        n = sess.revoke_all(s, u.id, now=now)
    print(f"password set for {email}; {n} session(s) revoked", file=out)


def _set_disabled(db: Database, args: argparse.Namespace, out: TextIO, disabled: bool) -> None:
    now = datetime.now(UTC)
    with db.write() as s:
        u = _user_by_email(s, args.email)
        u.disabled, u.updated_at = disabled, now
        n = sess.revoke_all(s, u.id, now=now) if disabled else 0
        email = u.email
    print(f"{'disabled' if disabled else 'enabled'} {email}" + (f"; {n} session(s) revoked" if disabled else ""),
          file=out)


def cmd_reassign_owner(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    with db.write() as s:
        src = s.get(UserRow, args.from_user)
        if src is None:
            raise CommandError(f"no user with id {args.from_user!r}")
        dst = _user_by_email(s, args.to_email)
        if dst.id == src.id:
            raise CommandError("source and target are the same user")
        src_id, dst_id, dst_email = src.id, dst.id, dst.email
        # M1-DESIGN 14.1: per-owner unique keys of the mfg tables would clash mid-command; refuse up front.
        signed = int(s.scalar(text("SELECT count(*) FROM esig_signatures WHERE owner_id = :o"), {"o": src.id}) or 0)
        if signed:                             # M7-DESIGN 0.1: the signature MAC covers the plant (owner_id)
            raise CommandError(f"the source plant holds {signed} electronic signature(s); signed records cannot be "
                               "moved to another owner")
        mfg_rows = {t.name: n for t in owned_tables() if t.name.startswith(("mfg_", "qa_", "esig_", "part11_"))
                    for n in [int(s.scalar(select(func.count()).select_from(t).where(t.c.owner_id == dst.id)) or 0)]
                    if n}
        if mfg_rows:
            listed = ", ".join(f"{k}: {v}" for k, v in mfg_rows.items())
            raise CommandError(f"the target user already has manufacturing data ({listed}); reset it in the app "
                               "first")
        counts: dict[str, int] = {}
        for t in owned_tables():
            if t.name == "audit_events":       # append-only; the chain hash covers owner_id (M5-DESIGN 7)
                continue
            if args.dry_run:
                counts[t.name] = int(s.scalar(select(func.count()).select_from(t)
                                              .where(t.c.owner_id == src.id)) or 0)
            else:
                res = s.execute(update(t).where(t.c.owner_id == src.id).values(owner_id=dst.id))
                counts[t.name] = int(res.rowcount or 0)
        if args.dry_run:
            s.rollback()
    verb = "would move" if args.dry_run else "moved"
    print(f"{verb} rows from {src_id} to {dst_id} ({dst_email}):", file=out)
    for name, n in counts.items():
        print(f"  {name}: {n}", file=out)


def cmd_list_users(db: Database, out: TextIO) -> None:
    with db.read() as s:
        rows = s.execute(select(UserRow.id, UserRow.email, UserRow.display_name, UserRow.is_local,
                                UserRow.disabled, UserRow.created_at, UserRow.last_login_at)
                         .order_by(UserRow.created_at, UserRow.id)).all()
    print("id\temail\tname\tlocal\tdisabled\tcreated_at\tlast_login_at", file=out)
    for r in rows:
        print("\t".join(["" if v is None else str(v) for v in
                         (r.id, r.email, r.display_name, r.is_local, r.disabled, sess.aware(r.created_at),
                          sess.aware(r.last_login_at))]), file=out)


def prune_jobs(s: Any, now: datetime, retention_days: int) -> dict[str, int]:
    """Jobs part of `prune` (Q5, B 2.9 retention; ORM statements in system scope): terminal jobs
    finished more than `retention_days` ago, and `job_workers` rows without a heartbeat for a day."""
    from datetime import timedelta

    from sqlalchemy import delete

    from .api.db import JobRow, JobWorkerRow

    jobs = s.execute(delete(JobRow).where(JobRow.status.in_(("succeeded", "failed", "cancelled")),
                                          JobRow.finished_at < now - timedelta(days=int(retention_days)))
                     .execution_options(synchronize_session=False))
    workers = s.execute(delete(JobWorkerRow).where(JobWorkerRow.heartbeat_at < now - timedelta(days=1))
                        .execution_options(synchronize_session=False))
    return {"jobs": int(jobs.rowcount or 0), "job_workers": int(workers.rowcount or 0)}


def cmd_prune(db: Database, out: TextIO, settings: Settings | None = None) -> None:
    now = datetime.now(UTC)
    retention = settings.job_retention_days if settings is not None else 30
    with db.write() as s:
        counts = prune_auth_tables(s, now)
        counts.update(prune_jobs(s, now, retention))
    for name, n in counts.items():
        print(f"{name}: {n} deleted", file=out)


class _CliContext:
    """The subset of `AppContext` the mfg services use (`settings`, `db`, `write_guard`)."""

    def __init__(self, settings: Settings, db: Database):
        self.settings, self.db = settings, db

    def write_guard(self) -> Any:
        import contextlib

        return contextlib.nullcontext()


def cmd_load_sample(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from .api.db.ownership import install as install_ownership
    from .api.db.ownership import owner_scope
    from .api.errors import ApiError
    from .api.mfg.services import samples
    from .mfg.samples import SAMPLES

    if args.sample not in SAMPLES:
        raise CommandError(f"unknown sample {args.sample!r} (choose from {', '.join(sorted(SAMPLES))})")
    with db.read() as s:
        if args.email:
            uid = _user_by_email(s, args.email).id
        else:
            u = s.get(UserRow, "usr_local")
            if u is None:   # pragma: no cover - ensure_schema creates it
                raise CommandError("the local user does not exist")
            uid = u.id
    install_ownership(db, single_user=uid == "usr_local")
    try:
        with owner_scope(uid):
            res = samples.load(_CliContext(settings, db), args.sample, bool(args.replace))
    except ApiError as exc:
        raise CommandError(f"{exc.message} (use --replace to replace the existing manufacturing data)"
                           if exc.code == "MFG_IMPORT_HAS_ERRORS" else exc.message) from None
    counts = res["result"]["counts"]
    total = sum(sum(v for k, v in c.items() if k in ("create", "update")) for c in counts.values()
                if isinstance(c, dict))
    print(f"loaded sample {args.sample} for {uid}: {total} row(s) created/updated; "
          f"health {'ok' if res['health']['ok'] else 'has findings'}", file=out)


def _owners(s: Any, owner: str | None) -> list[str]:
    from .api.mfg.db_models import MfgPlantRow

    if owner:
        return [owner]
    return sorted(set(s.execute(select(MfgPlantRow.owner_id)).scalars()))


def cmd_trace_backfill(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    from .api.mfg.services.trace import backfill

    with db.write() as s:
        r = backfill(s, args.owner)
    print(f"trace backfill: {r['postings']} posting(s), {r['serials']} serial(s), {r['edges_added']} edge(s) added "
          f"in {r['duration_ms']} ms", file=out)


def cmd_audit_verify(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    from .api.audit_chain import verify
    from .api.db.models import AuditEventRow

    bad = []
    with db.read() as s:
        owners = [args.owner] if args.owner else [None] + sorted(
            {o for o in s.execute(select(AuditEventRow.owner_id).distinct()).scalars() if o})
        for o in owners:
            r = verify(s, o)
            label = o or "(platform)"
            if r["ok"]:
                print(f"{label}: ok, {r['checked']} row(s)", file=out)
            else:
                print(f"{label}: BROKEN at audit row {r['first_broken_id']} after {r['checked']} good row(s)", file=out)
                bad.append(label)
    if bad:
        raise CommandError(f"audit chain broken for {', '.join(bad)}")


def cmd_part11_export(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    """M7-DESIGN 4.5: write a Part 11 export zip to ARCHIVE_DIR/<owner>/part11/ (no export row; offline use)."""
    from .api.db.models import new_id
    from .api.db.ownership import owner_scope
    from .api.mfg.services.part11 import EXPORT_MODELS, write_export

    if not settings.archive_dir:
        raise CommandError("ARCHIVE_DIR is not set")
    types = [x.strip() for x in (args.types or "").split(",") if x.strip()] or sorted(EXPORT_MODELS)
    bad = [x for x in types if x not in EXPORT_MODELS]
    if bad:
        raise CommandError(f"unknown record type(s): {', '.join(bad)}")
    with owner_scope(args.owner), db.read() as s:
        res = write_export(s, args.owner, new_id("p1x_"), {"from": args.from_, "to": args.to, "record_types": types},
                           settings.archive_dir, "manage.py")
    print(f"part11 export: {res['file_path']} sha256 {res['sha256']} {res['manifest']['counts']}", file=out)


def cmd_archive(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from .api.mfg.services import maintenance as M

    before = datetime.combine(datetime.strptime(args.before, "%Y-%m-%d").date(), datetime.min.time(), UTC)
    classes = [c.strip() for c in (args.classes or ",".join(M.CLASSES)).split(",") if c.strip()]
    bad = [c for c in classes if c not in M.CLASSES]
    if bad:
        raise CommandError(f"unknown class(es) {', '.join(bad)} (choose from {', '.join(M.CLASSES)})")
    if not settings.archive_dir and not args.purge:
        raise CommandError("ARCHIVE_DIR is not set")
    with db.write() as s:
        for o in _owners(s, args.owner):
            m = M.archive(s, o, before, classes, settings.archive_dir, purge=bool(args.purge))
            for c, info in m["classes"].items():
                print(f"{o} {c}: {info['rows']} archived in {len(info['files'])} file(s), {info['purged']} purged",
                      file=out)


def cmd_create_org(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from types import SimpleNamespace

    from .api.errors import ApiError
    from .orgs.model import OrgIn
    from .orgs.service import create_org

    with db.read() as s:
        uid = _user_by_email(s, args.admin_email).id
    try:
        inp = OrgIn(name=args.name, slug=args.slug)
        r = create_org(SimpleNamespace(settings=settings, db=db), uid, inp, operator=True)
    except ApiError as e:
        raise CommandError(e.message) from None
    except ValueError as e:
        raise CommandError(str(e).splitlines()[0]) from None
    print(f"created organisation {r['slug']} ({r['id']}); org admin {args.admin_email}", file=out)


def cmd_convert_plant(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    from .api.errors import ApiError
    from .orgs.service import convert_plant

    with db.read() as s:
        uid = _user_by_email(s, args.from_user).id
    try:
        r = convert_plant(db, uid, args.org, args.code, args.name, dry_run=bool(args.dry_run))
    except ApiError as e:
        raise CommandError(e.message) from None
    moved = sum(r["rows"].values())
    print(f"{'would move' if args.dry_run else 'moved'} {moved} row(s) of {args.from_user} to plant {args.code} "
          f"({r['plant_owner_id']}); {args.from_user} is plant_admin", file=out)
    for k, v in sorted(r["rows"].items()):
        if v:
            print(f"  {k}: {v}", file=out)


def cmd_trace_matrix(args: argparse.Namespace, out: TextIO) -> int:
    from .validation import register, trace

    m = trace.build(register.load(args.register) if args.register else None, junit=args.junit or [])
    if args.out:
        for p in trace.write(m, args.out):
            print(f"wrote {p}", file=out)
    print(f"requirements {m['requirements']}, covered {m['covered']}, gaps {len(m['gaps'])} "
          f"(high risk {m['high_risk_gaps']})", file=out)
    for g in m["gaps"]:
        print(f"  gap: {g['id']} ({g['risk']}) {g['title']}", file=out)
    return 0 if m["ok"] else 1


def _plant_owner(db: Database, plant: str) -> str:
    from sqlalchemy import or_

    from .api.mfg.db_models_m5 import IntSettingsRow, OrgPlantRow

    with db.read() as s:
        hit = s.execute(select(OrgPlantRow.plant_owner_id).where(or_(OrgPlantRow.code == plant,
                                                                     OrgPlantRow.plant_owner_id == plant))).first()
        if hit is None:
            hit = s.execute(select(IntSettingsRow.owner_id).where(or_(IntSettingsRow.plant_code == plant,
                                                                      IntSettingsRow.owner_id == plant))).first()
        if hit is None and plant.startswith("usr_"):
            return plant
    if hit is None:
        raise CommandError(f"unknown plant {plant!r} (organisation plant code, integration plant code or owner id)")
    return hit[0]


def cmd_config_baseline(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from .api.db.ownership import owner_scope
    from .api.mfg.services.valid import create_in

    _owned(db)                                   # without it the baseline snapshot reads every plant's rows
    owner = _plant_owner(db, args.plant)
    with owner_scope(owner), db.write() as s:
        r = create_in(s, args.label or "CLI baseline", owner)
        print(f"{r.id} {r.sha256}", file=out)


def _owned(db: Database) -> None:
    """Owner filtering + owner stamping for CLI commands that run service code in a plant's scope."""
    from .api.db.ownership import install

    install(db, single_user=False)


class _CliCtx:
    """Minimal application context for M10 CLI commands that reuse service code (IQ facts, package build)."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db, self.settings = db, settings


def cmd_iq_check(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> int:
    import json

    from .api.db.ownership import owner_scope
    from .api.mfg.services.m2util import plant
    from .validation import iqcheck

    _owned(db)
    owner = _plant_owner(db, args.plant)
    with owner_scope(owner), db.read() as s:
        res = iqcheck.result(plant(s).name, iqcheck.evaluate(iqcheck.gather(_CliCtx(db, settings), s)))
    if args.json:
        print(json.dumps(res, default=str, indent=1), file=out)
    else:
        for c in res["checks"]:
            print(f"{c['status']:5} {c['code']:15} {c['label']} {c['observed'] if c['observed'] is not None else ''}",
                  file=out)
        print("IQ " + ("pass" if res["ok"] else "FAIL"), file=out)
    return 0 if res["ok"] else 1


def cmd_validation_package(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from pathlib import Path

    from .api.db.models import new_id, utcnow
    from .api.db.ownership import owner_scope
    from .api.mfg.db_models_m10 import ValPackageRow
    from .api.mfg.services import valpkg
    from .api.mfg.services.m10common import number

    _owned(db)
    owner = _plant_owner(db, args.plant)
    junit = Path(args.junit).read_text(encoding="utf-8") if args.junit else None
    with owner_scope(owner), db.write() as s:
        now = utcnow()
        r = ValPackageRow(id=new_id("vpk_"), number=number(s, "VP", ValPackageRow), kind=args.kind,
                          params={"label": "CLI", "junit": bool(junit)}, status="running", baseline_id=None,
                          prev_baseline_id=None, manifest=None, sha256=None, file_path=None, data=None, size=None,
                          error=None, row_version=1, created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        valpkg.build_in(_CliCtx(db, settings), s, r, junit, owner)
        number_, sha, data = r.number, r.sha256, bytes(r.data or b"")
    if args.out:
        d = Path(args.out)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{number_}.zip").write_bytes(data)
        print(f"wrote {d / f'{number_}.zip'}", file=out)
    print(f"{number_} {sha} {len(data)} bytes", file=out)


def cmd_record_evidence(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    import json
    from pathlib import Path
    from types import SimpleNamespace

    from .api.db.ownership import owner_scope
    from .api.mfg.services import valpkg
    from .validation.model import EvidenceInput

    _owned(db)
    owner = _plant_owner(db, args.plant)
    body = EvidenceInput(kind=args.kind, title=args.title, provisional=args.provisional,
                         content=json.loads(Path(args.file).read_text(encoding="utf-8")))
    ctx = SimpleNamespace(db=db, write_guard=_null_guard)
    with owner_scope(owner):
        rec = valpkg.upload_evidence(ctx, SimpleNamespace(user_id=owner), body)
    print(f"{rec['number']} {rec['sha256']}", file=out)


def _null_guard() -> Any:
    import contextlib

    return contextlib.nullcontext()


def cmd_plant_template(db: Database, args: argparse.Namespace, out: TextIO) -> None:
    import json
    from pathlib import Path

    from .api.db.ownership import owner_scope
    from .api.errors import ApiError
    from .api.mfg.services import plant_template

    _owned(db)
    owner = _plant_owner(db, args.plant)
    if args.action == "export":
        with owner_scope(owner), db.read() as s:
            t = plant_template.export(s)
        Path(args.out).write_text(json.dumps(t, default=str, indent=1, sort_keys=True), encoding="utf-8")
        print(f"wrote {args.out}", file=out)
        return
    if not args.file or not args.reason:
        raise CommandError("plant-template apply needs --file and --reason")
    t = json.loads(Path(args.file).read_text(encoding="utf-8"))
    try:
        with owner_scope(owner), db.write() as s:
            res = plant_template.apply(s, t, reason=args.reason, actor=owner)
    except ApiError as exc:
        raise CommandError(f"{exc.code}: {exc.message}") from None
    print(json.dumps(res, sort_keys=True), file=out)


def cmd_load_seed(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    from .loadseed import seed

    if args.email:
        with db.read() as s:
            owner = _user_by_email(s, args.email).id
    else:
        owner = "usr_local"
    from .loadseed import SeedRefused

    if not (args.replace_all_data and args.yes):
        raise CommandError("load-seed deletes all manufacturing data of the plant: pass --replace-all-data --yes")
    try:
        if args.profile.endswith("-network"):           # M9-DESIGN 12.2: an organisation of 3 plants + 2 DCs
            from .loadseed import seed_network

            if not args.org or not args.email:
                raise CommandError("network profiles need --org <slug> and --email <org admin>")
            res = seed_network(db, settings, owner, args.org, profile=args.profile, rng_seed=args.seed,
                               force=args.force)
        else:
            res = seed(db, owner, profile=args.profile, rng_seed=args.seed, force=args.force)
    except SeedRefused as e:
        raise CommandError(str(e)) from None
    for k, v in res.items():
        print(f"{k}: {v}", file=out)


def cmd_load_org_sample(db: Database, settings: Settings, args: argparse.Namespace, out: TextIO) -> None:
    """M9-DESIGN 12.1: `load-org-sample meddev_m9 --org <slug> --email <org admin> --replace` (replaces the data of
    the organisation's QC, US1 and DCUS workspaces; refused when a plant runs in Part 11 mode)."""
    from .api.errors import ApiError
    from .api.mfg.services.samples_m9 import load_org_sample
    from .api.mfg.services.samples_m10 import load_org_sample_m10

    if args.sample not in ("meddev_m9", "meddev_m10"):
        raise CommandError("unknown organisation sample (choose from meddev_m9, meddev_m10)")
    if not args.replace:
        raise CommandError("the sample replaces the data of the QC, US1 and DCUS plants: pass --replace")
    _owned(db)                                   # plants and their rows must be owner-stamped, as `load-sample` does
    with db.read() as s:
        uid = _user_by_email(s, args.email).id
    try:
        res = (load_org_sample_m10 if args.sample == "meddev_m10" else load_org_sample)(
            _CliContext(settings, db), uid, args.org)
    except ApiError as exc:
        raise CommandError(exc.message) from None
    print(f"loaded {args.sample} into {args.org}: network run {res['net_run']['number']} "
          f"({res['net_run']['status']}), published cycle {res['published_cycle']}, current cycle {res['cycle']}",
          file=out)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m superplanner.manage", description="SuperPlanner admin commands")
    p.add_argument("--url", help="database URL (default: DATABASE_URL)")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("--email", required=True)
    c.add_argument("--name")
    c.add_argument("--password-stdin", action="store_true", required=True)
    c = sub.add_parser("set-password")
    c.add_argument("--email", required=True)
    c.add_argument("--password-stdin", action="store_true", required=True)
    for name in ("disable-user", "enable-user"):
        sub.add_parser(name).add_argument("--email", required=True)
    c = sub.add_parser("reassign-owner")
    c.add_argument("--from", dest="from_user", default="usr_local")
    c.add_argument("--to-email", required=True)
    c.add_argument("--dry-run", action="store_true")
    sub.add_parser("list-users")
    sub.add_parser("prune")
    c = sub.add_parser("load-sample")
    c.add_argument("--sample", default="kavach")
    c.add_argument("--email", help="owner of the data (default: the local user, AUTH_MODE=single_user)")
    c.add_argument("--replace", action="store_true", help="delete this user's manufacturing data first")
    c = sub.add_parser("trace-backfill")
    c.add_argument("--owner", help="plant owner id (default: every plant)")
    c = sub.add_parser("part11-export")
    c.add_argument("--owner", required=True, help="plant owner id")
    c.add_argument("--from", dest="from_", required=True, help="YYYY-MM-DD")
    c.add_argument("--to", required=True, help="YYYY-MM-DD")
    c.add_argument("--types", help="comma list of record types (default: all)")
    c = sub.add_parser("audit-verify")
    c.add_argument("--owner", help="workspace owner id (default: every chain)")
    c = sub.add_parser("archive")
    c.add_argument("--before", required=True, help="YYYY-MM-DD (rows created before this date)")
    c.add_argument("--classes", help="comma list (default: every class)")
    c.add_argument("--owner", help="plant owner id (default: every plant)")
    c.add_argument("--purge", action="store_true", help="delete the purgeable classes after archiving")
    c = sub.add_parser("create-org")
    c.add_argument("--name", required=True)
    c.add_argument("--slug", required=True)
    c.add_argument("--admin-email", required=True)
    c = sub.add_parser("convert-plant")
    c.add_argument("--from-user", required=True, help="email of the person whose plant moves")
    c.add_argument("--org", required=True, help="organisation slug")
    c.add_argument("--code", required=True, help="plant code in the organisation")
    c.add_argument("--name")
    c.add_argument("--dry-run", action="store_true")
    c = sub.add_parser("trace-matrix")
    c.add_argument("--junit", nargs="*", help="JUnit XML result files")
    c.add_argument("--out", help="output directory (CSV, HTML, JSON)")
    c.add_argument("--register", help="requirement register (default docs/validation/requirements.yaml)")
    c = sub.add_parser("config-baseline")
    c.add_argument("--plant", required=True, help="organisation plant code, integration plant code or owner id")
    c.add_argument("--label")
    c = sub.add_parser("iq-check")
    c.add_argument("--plant", required=True)
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("validation-package")
    c.add_argument("--plant", required=True)
    c.add_argument("--kind", default="full", choices=["full", "iq", "oq", "pq", "periodic"])
    c.add_argument("--junit", help="OQ JUnit XML")
    c.add_argument("--out", help="directory for the zip")
    c = sub.add_parser("record-evidence")
    c.add_argument("--plant", required=True)
    c.add_argument("--kind", required=True, choices=["ha_drill", "load_report", "ha_rehearsal", "other"])
    c.add_argument("--title", required=True)
    c.add_argument("--file", required=True, help="JSON document")
    c.add_argument("--provisional", action="store_true")
    c = sub.add_parser("plant-template")
    c.add_argument("action", choices=["export", "apply"])
    c.add_argument("--plant", required=True)
    c.add_argument("--out")
    c.add_argument("--file")
    c.add_argument("--reason")
    c = sub.add_parser("load-org-sample")
    c.add_argument("sample")
    c.add_argument("--org", required=True)
    c.add_argument("--email", required=True, help="an org admin")
    c.add_argument("--replace", action="store_true", help="required: the plants' data is replaced")
    c = sub.add_parser("load-seed")
    c.add_argument("--profile", default="bd", choices=["bd", "small", "bd-network", "small-network"])
    c.add_argument("--org", help="organisation slug (network profiles)")
    c.add_argument("--email", help="owner of the data (default: the local user)")
    c.add_argument("--seed", type=int, default=8)
    c.add_argument("--replace-all-data", action="store_true", help="required: the plant's data is replaced")
    c.add_argument("--yes", action="store_true", help="required: confirm")
    c.add_argument("--force", action="store_true", help="also when the plant has inventory postings")
    return p


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None,
         stdin: TextIO | None = None) -> int:
    out, err, stdin = out or sys.stdout, err or sys.stderr, stdin or sys.stdin
    args = build_parser().parse_args(argv)
    if args.command == "trace-matrix":              # M8: repository scan, no database
        return cmd_trace_matrix(args, out)
    try:
        settings = Settings(database_url=args.url) if args.url else Settings()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=err)
        return 2
    db = Database.from_settings(settings, service="manage")
    try:
        with system_scope():
            migrate.ensure_schema(db, settings)
            cmd = args.command
            if cmd == "create-user":
                cmd_create_user(db, settings, args, out, stdin)
            elif cmd == "set-password":
                cmd_set_password(db, settings, args, out, stdin)
            elif cmd in ("disable-user", "enable-user"):
                _set_disabled(db, args, out, cmd == "disable-user")
            elif cmd == "reassign-owner":
                cmd_reassign_owner(db, args, out)
            elif cmd == "list-users":
                cmd_list_users(db, out)
            elif cmd == "load-sample":
                cmd_load_sample(db, settings, args, out)
            elif cmd == "trace-backfill":
                cmd_trace_backfill(db, args, out)
            elif cmd == "audit-verify":
                cmd_audit_verify(db, args, out)
            elif cmd == "part11-export":
                cmd_part11_export(db, settings, args, out)
            elif cmd == "archive":
                cmd_archive(db, settings, args, out)
            elif cmd == "create-org":
                cmd_create_org(db, settings, args, out)
            elif cmd == "convert-plant":
                cmd_convert_plant(db, args, out)
            elif cmd == "config-baseline":
                cmd_config_baseline(db, settings, args, out)
            elif cmd == "load-seed":
                cmd_load_seed(db, settings, args, out)
            elif cmd == "load-org-sample":
                cmd_load_org_sample(db, settings, args, out)
            elif cmd == "iq-check":
                return cmd_iq_check(db, settings, args, out)
            elif cmd == "validation-package":
                cmd_validation_package(db, settings, args, out)
            elif cmd == "record-evidence":
                cmd_record_evidence(db, args, out)
            elif cmd == "plant-template":
                cmd_plant_template(db, args, out)
            else:
                cmd_prune(db, out, settings)
        return 0
    except CommandError as exc:
        print(f"error: {exc}", file=err)
        return 1
    except migrate.SchemaError as exc:
        print(f"schema error: {exc}", file=err)
        return 3
    finally:
        db.dispose()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
