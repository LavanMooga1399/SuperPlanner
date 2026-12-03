"""S5 validation and rollout (M10-DESIGN 8, 9.4; M10-VAL-01..03, M10-ENT-04): trace matrix gate, IQ check, package
zip with manifest and baseline diff, signed approval, evidence upload, plant template export/apply."""

from __future__ import annotations

import io
import json
import time

import pytest

from m10_helpers import World, signature


@pytest.fixture
def world(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)
    w = World(db_url)
    yield w
    w.close()


@pytest.mark.req("M10-VAL-01")
def test_trace_matrix_exit_1_on_untested_high_m10_requirement(tmp_path):
    from superplanner import manage
    from superplanner.validation import register

    reg = tmp_path / "reg.yaml"
    reg.write_text(register.DEFAULT_PATH.read_text() + '\n- {id: M10-ZZ-99, title: "Untested M10 control", '
                   'source: "M10-DESIGN 8", risk: high, assurance: scripted, intended_use: gxp}\n')
    out = io.StringIO()
    assert manage.main(["trace-matrix", "--register", str(reg)], out=out) == 1
    assert "M10-ZZ-99" in out.getvalue()


@pytest.mark.req("M10-VAL-02")
def test_iq_evaluate_archive_unwritable_and_skew():
    from superplanner.validation import iqcheck

    facts = {"app_version": "1.10.0", "git_sha": "abc", "migration": "0013_m10", "migration_head": "0013_m10",
             "db_superuser": False, "db_tls": True, "clock_skew_ms": 3000.0, "secrets_key": True,
             "archive_dir": "/nonexistent", "archive_writable": iqcheck._writable("/proc/nonexistent/x"),
             "residency_ok": True, "residency_mismatches": [], "backups_declared": True, "db_ok": True,
             "part11": True, "policies": 12}
    checks = iqcheck.evaluate(facts)
    fails = sorted(c["code"] for c in checks if c["status"] == "fail")
    assert fails == ["archive_dir", "clock_skew"]
    assert all(c["status"] in ("pass", "skip") for c in checks if c["code"] not in fails)
    assert iqcheck.result("QC", checks)["ok"] is False


def _wait(api, pid):
    for _ in range(150):
        r = api.get(f"/validation/packages/{pid}")
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.2)
    raise AssertionError("package did not finish")


@pytest.mark.req("M10-VAL-03")
def test_package_manifest_baseline_diff_and_signed_approval(world, tmp_path):
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.db_models_m7 import EsigPolicyRow
    from superplanner.validation.package import verify

    o = world.owner.api
    o.get("/esig/policies")
    iq = o.req("POST", "/validation/iq-check", 200).json()
    assert {c["code"] for c in iq["checks"]} >= {"archive_dir", "clock_skew", "migration_head"}
    ev = o.req("POST", "/validation/evidence", 201, json={"kind": "ha_drill", "title": "Compose drill",
                                                          "content": {"rto_s": 21.5, "rpo_lost": 0}}).json()
    assert ev["kind"] == "evidence" and len(ev["sha256"]) == 64
    p1 = _wait(o, o.post("/validation/packages", {"kind": "full", "label": "First"}, status=202)["id"])
    assert p1["status"] == "completed", p1
    with owner_scope(world.oid), world.app.state.ctx.db.write() as s:
        pol = s.query(EsigPolicyRow).filter_by(record_type="ncr", action="approve").one()
        pol.auth = "password_totp" if pol.auth == "password" else "password"
    p2 = _wait(o, o.post("/validation/packages", {"kind": "full"}, status=202)["id"])
    assert p2["status"] == "completed" and p2["prev_baseline_id"] == p1["baseline_id"]
    paths = [c["path"] for c in p2["manifest"]["baseline_diff"]]
    assert "esig_policies.ncr.approve.auth" in paths
    z = o.req("GET", f"/validation/packages/{p2['id']}/download", 200).content
    v = verify(z)
    assert v["ok"], v
    import zipfile

    names = zipfile.ZipFile(io.BytesIO(z)).namelist()
    for n in ("plan.md", "csa.md", "iq/iq.pdf", "baseline/diff.json", "periodic/periodic-review.pdf",
              "evidence/index.json", "pq/pq-template.md", "manifest.json.sha256"):
        assert n in names
    evi = json.loads(zipfile.ZipFile(io.BytesIO(z)).read("evidence/index.json"))
    assert evi[0]["sha256"] == ev["sha256"]
    # signed approval: reviewed (qa_engineer) then approved (qa_approver), password + TOTP
    eng = world.member("vera", ["qa_engineer"], with_totp=True)
    apr = world.member("arno", ["qa_approver"], with_totp=True)
    o.err("POST", f"/validation/packages/{p2['id']}/approve", 422, "ESIG_REQUIRED", json={})
    eng.api.req("POST", f"/validation/packages/{p2['id']}/approve", 202, json={"signature": signature(
        eng, "validation_package", p2["id"], "approve", "reviewed", totp_code=eng.code())})
    done = apr.api.req("POST", f"/validation/packages/{p2['id']}/approve", 200, json={"signature": signature(
        apr, "validation_package", p2["id"], "approve", "approved", totp_code=apr.code())}).json()
    assert done["status"] == "approved" and len(done["signatures"]) == 2


@pytest.mark.req("M10-ENT-04")
def test_plant_template_export_apply(world):
    from sqlalchemy import select

    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.db_models import MfgPlantRow
    from superplanner.api.mfg.db_models_m7 import EsigPolicyRow, QaInspectionPlanRow, QaSamplingSchemeRow
    from superplanner.api.mfg.services import plant_template

    o = world.owner.api
    item = o.item("SYR-5", "make", lot_controlled=True)
    world.member("qa", ["qa_engineer"])
    o.get("/esig/policies")
    sc = o.post("/qa/schemes", {"code": "FIX3", "name": "Fixed 3", "kind": "fixed", "fixed_n": 3})
    o.post(f"/qa/schemes/{sc['id']}/approve", {}, status=200)
    pl = o.post("/qa/plans", {"name": "Final", "item_id": item["id"], "scope": "final", "scheme_id": sc["id"],
                              "characteristics": [{"seq": 10, "code": "GLIDE", "name": "Glide force",
                                                   "kind": "variable", "severity": "major", "lsl": 2.0, "usl": 5.0,
                                                   "unit": "N"}]})
    o.post(f"/qa/plans/{pl['id']}/approve", {}, status=200)
    db = world.app.state.ctx.db
    with owner_scope(world.oid), db.write() as s:
        s.execute(select(MfgPlantRow)).scalars().one().qa_settings = {"dhr_required": True}
    with owner_scope(world.oid), db.read() as s:
        t = json.loads(json.dumps(plant_template.export(s), default=str))
    assert t["settings"]["qa_settings"]["dhr_required"] is True and "part11_mode" not in t["settings"]
    assert t["inspection_plans"][0]["scheme_code"] == "FIX3" and t["esig_policies"]
    assert list(t["roles"].values()) == [["qa_engineer"]]
    # target: a second plant with the same item master (moved by the M5 export), roles for a known user
    tgt = world._person("target-owner@m10.example", None)
    from superplanner.api.db.models import AuditEventRow, new_id
    from superplanner.api.mfg import repo
    from superplanner.api.mfg.db_models import MfgItemRow

    with owner_scope(world.oid), db.read() as s:
        src = s.get(MfgItemRow, item["id"])
        cols = {c.key: getattr(src, c.key) for c in MfgItemRow.__mapper__.column_attrs if c.key not in ("id",
                                                                                                         "owner_id")}
    with owner_scope(tgt.user_id), db.write() as s:
        repo.lock_plant(s)
        s.add(MfgItemRow(id=new_id("itm_"), **cols))
        s.flush()
        res = plant_template.apply(s, t, reason="Rollout plant B from QC template", actor=tgt.user_id)
    assert res["inspection_plans"] == 1 and res["sampling_schemes"] == 1 and res["policies"] >= 1
    assert res["part11_mode"] is False and res["roles"] == 1
    with owner_scope(tgt.user_id), db.read() as s:
        p = s.execute(select(MfgPlantRow)).scalars().one()
        assert p.qa_settings == {"dhr_required": True} and p.part11_mode is False
        assert {r.status for r in s.execute(select(QaInspectionPlanRow)).scalars()} == {"draft"}
        assert {r.status for r in s.execute(select(QaSamplingSchemeRow)).scalars()} == {"draft"}
        assert s.execute(select(EsigPolicyRow)).scalars().first() is not None
        rows = s.execute(select(AuditEventRow).where(AuditEventRow.action == "template_apply",
                                                     AuditEventRow.owner_id == tgt.user_id)).scalars().all()
        assert rows and all(r.reason == "Rollout plant B from QC template" for r in rows)


@pytest.mark.req("M10-VAL-03")
def test_cli_iq_package_evidence_template(world, db_url, tmp_path):
    from superplanner import manage
    from superplanner.validation.package import verify

    world.owner.api.get("/esig/policies")
    oid = world.oid
    out = io.StringIO()
    rc = manage.main(["--url", db_url, "iq-check", "--plant", oid, "--json"], out=out)
    assert rc in (0, 1) and json.loads(out.getvalue())["checks"]
    (tmp_path / "drill.json").write_text('{"rto_s": 30}')
    out = io.StringIO()
    assert manage.main(["--url", db_url, "record-evidence", "--plant", oid, "--kind", "ha_drill", "--title",
                        "Drill", "--file", str(tmp_path / "drill.json")], out=out) == 0
    out = io.StringIO()
    assert manage.main(["--url", db_url, "validation-package", "--plant", oid, "--kind", "iq", "--out",
                        str(tmp_path)], out=out) == 0, out.getvalue()
    zf = next(tmp_path.glob("VP-*.zip"))
    assert verify(zf.read_bytes())["ok"]
    t = tmp_path / "t.json"
    assert manage.main(["--url", db_url, "plant-template", "export", "--plant", oid, "--out", str(t)], out=out) == 0
    assert json.loads(t.read_text())["format"] == "superplanner.plant-template.v1"
