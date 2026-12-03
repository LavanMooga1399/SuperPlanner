"""Validation package (M10-DESIGN 8): plan, CSA rationale, requirement register, trace matrix, IQ / OQ reports, PQ
templates, configuration baseline + diff to the previous package, release notes, change-control procedure,
evidence list and periodic review -> zip with `manifest.json` and `manifest.json.sha256`.

`build` is called inside a session bound to the plant; PDFs come from `render` (layout `validation`).
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .register import REPO

TEMPLATES = REPO / "docs" / "validation" / "templates"
STATEMENT = ("Supplier evidence for the customer's validation; the customer's quality system remains the system of "
             "record for validation decisions.")


def _fill(name: str, values: dict[str, Any]) -> bytes:
    p = TEMPLATES / name
    text = p.read_text(encoding="utf-8") if p.exists() else f"# {name}\n"
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text.encode("utf-8")


def _junit_summary(xml: str | None) -> dict[str, Any]:
    if not xml:
        return {"provided": False}
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        return {"provided": True, "error": str(exc)[:200]}
    cases = list(root.iter("testcase"))
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    return {"provided": True, "tests": len(cases), "failed": failed, "skipped": skipped,
            "passed": len(cases) - failed - skipped}


def _pdf(title: str, sections: list[dict[str, Any]], number: str, sha: str, at: datetime, plant: str) -> bytes:
    from ..render import layouts as LAY
    from ..render import pdf as PDF

    d = LAY.build("validation", {"sections": sections}, plant=plant, number=number, version=None,
                  content_sha256=sha, created_at=at, generated_at_local=at.strftime("%Y-%m-%d %H:%M:%S UTC"),
                  title=title)
    return PDF.render(d)[0]


def build(*, number: str, kind: str, plant: str, at: datetime, iq: dict[str, Any] | None,
          baseline: dict[str, Any], baseline_sha: str, prev_baseline: dict[str, Any] | None,
          prev_baseline_sha: str | None, junit_xml: str | None, evidence: list[dict[str, Any]],
          periodic: dict[str, Any] | None) -> tuple[bytes, dict[str, Any]]:
    """(zip bytes, manifest)."""
    from .. import migrate
    from . import trace
    from .baseline import diff

    at = at.astimezone(UTC)
    app = baseline.get("app") or {}
    vals = {"plant": plant, "package": number, "generated_at": at.isoformat(), "app_version": app.get("version", ""),
            "git_sha": app.get("git_sha") or "", "migration_head": migrate.HEAD}
    files: dict[str, tuple[bytes, str]] = {}
    files["plan.md"] = (_fill("plan.md", vals), "plan")
    files["csa.md"] = (_fill("csa.md", vals), "csa")
    files["change-control.md"] = (_fill("change-control.md", vals), "change_control")
    reg = REPO / "docs" / "validation" / "requirements.yaml"
    if reg.exists():
        files["register/requirements.yaml"] = (reg.read_bytes(), "register")
    junit_paths = []
    if junit_xml:
        import tempfile

        tmp = Path(tempfile.mkdtemp(prefix="sp-oq-")) / "junit.xml"
        tmp.write_text(junit_xml, encoding="utf-8")
        junit_paths.append(tmp)
    try:
        m = trace.build(junit=junit_paths)
        files["trace/trace-matrix.csv"] = (trace.to_csv(m), "trace")
        files["trace/trace-matrix.html"] = (trace.to_html(m), "trace")
        tsum = {k: m[k] for k in ("requirements", "covered", "high_risk_gaps", "ok")}
    except Exception as exc:                              # noqa: BLE001 - repository not shipped (image)
        tsum = {"error": f"{exc.__class__.__name__}: {str(exc)[:200]}"}
    oq = {"junit": _junit_summary(junit_xml), "trace": tsum}
    files["oq/oq-report.json"] = (json.dumps(oq, sort_keys=True, indent=1).encode(), "oq")
    if kind in ("full", "pq"):
        files["pq/pq-template.md"] = (_fill("pq-template.md", vals), "pq")
        files["pq/ha-rehearsal.md"] = (_fill("ha-rehearsal.md", vals), "pq")
    if iq is not None:
        files["iq/iq.json"] = (json.dumps(iq, sort_keys=True, indent=1, default=str).encode(), "iq")
        rows = [[c["code"], c["label"], c["status"], json.dumps(c.get("observed"), default=str)] for c in iq["checks"]]
        files["iq/iq.pdf"] = (_pdf("Installation qualification report", [
            {"title": f"IQ check - {'pass' if iq['ok'] else 'fail'}", "rows": [["Plant", plant],
                                                                             ["At", str(iq["at"])]]},
            {"title": "Checks", "table": {"columns": ["Code", "Check", "Status", "Observed"], "rows": rows}}],
            number, baseline_sha, at, plant), "iq")
    bdiff = diff(prev_baseline, baseline) if prev_baseline is not None else []
    files["baseline/baseline.json"] = (json.dumps(baseline, sort_keys=True, indent=1, default=str).encode(),
                                       "baseline")
    files["baseline/diff.json"] = (json.dumps({"from": prev_baseline_sha, "to": baseline_sha, "changes": bdiff},
                                              sort_keys=True, indent=1, default=str).encode(), "baseline")
    notes = [f"# Release notes - {number}", "", f"Application {vals['app_version']} ({vals['git_sha'] or '-'}), "
             f"schema {vals['migration_head']}.", "", "## Configuration changes since the previous package", ""]
    notes += [f"- `{c.get('path')}` {c.get('kind')}" for c in bdiff] or ["- none"]
    files["release-notes.md"] = ("\n".join(notes).encode(), "release_notes")
    files["evidence/index.json"] = (json.dumps(evidence, sort_keys=True, indent=1, default=str).encode(), "evidence")
    if periodic is not None:
        files["periodic/periodic-review.json"] = (json.dumps(periodic, sort_keys=True, indent=1,
                                                             default=str).encode(), "periodic")
        files["periodic/periodic-review.pdf"] = (_pdf("Periodic review", [
            {"title": "Summary", "rows": [[k, v] for k, v in periodic.items() if not isinstance(v, (dict, list))]},
            {"title": "Audit chain", "rows": [[k, v] for k, v in (periodic.get("audit_verify") or {}).items()]},
            {"title": "Configuration drift", "table": {"columns": ["Path", "Change"], "rows": [
                [c.get("path"), c.get("kind")] for c in periodic.get("config_drift") or []]}}],
            number, baseline_sha, at, plant), "periodic")
    manifest = {"package": number, "kind": kind, "plant": plant, "app_version": vals["app_version"],
                "git_sha": vals["git_sha"], "migration_head": migrate.HEAD, "generated_at": at.isoformat(),
                "baseline_sha256": baseline_sha, "prev_baseline_sha256": prev_baseline_sha, "baseline_diff": bdiff,
                "files": [{"path": k, "sha256": hashlib.sha256(v[0]).hexdigest(), "size": len(v[0]), "kind": v[1]}
                          for k, v in sorted(files.items())], "statement": STATEMENT}
    mbytes = json.dumps(manifest, sort_keys=True, indent=1, default=str).encode("utf-8")
    msha = hashlib.sha256(mbytes).hexdigest()
    buf = io.BytesIO()
    stamp = (at.year, at.month, at.day, at.hour, at.minute, at.second)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted({**{k: v[0] for k, v in files.items()}, "manifest.json": mbytes,
                                  "manifest.json.sha256": f"{msha}  manifest.json\n".encode()}.items()):
            zi = zipfile.ZipInfo(name, date_time=stamp)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    return buf.getvalue(), {**manifest, "manifest_sha256": msha}


def verify(data: bytes) -> dict[str, Any]:
    """Check a package zip: manifest sha256 and every file's sha256."""
    z = zipfile.ZipFile(io.BytesIO(data))
    man = z.read("manifest.json")
    ok_m = z.read("manifest.json.sha256").decode().split()[0] == hashlib.sha256(man).hexdigest()
    m = json.loads(man)
    bad = [f["path"] for f in m["files"] if hashlib.sha256(z.read(f["path"])).hexdigest() != f["sha256"]]
    return {"ok": ok_m and not bad, "manifest_ok": ok_m, "bad_files": bad, "files": len(m["files"])}
