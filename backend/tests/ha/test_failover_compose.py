"""HA failover drill (M10-DESIGN 9.2, M10-ENT-05): the evaluation logic always; the compose run only with
SP_HA_COMPOSE=1 (Docker, `docker compose --profile ha up -d` already running, credentials in SP_HA_EMAIL /
SP_HA_PASSWORD)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ha" / "failover_drill.py"


def _drill():
    spec = importlib.util.spec_from_file_location("failover_drill", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.req("M10-ENT-05")
def test_drill_analysis_and_evidence(tmp_path):
    d = _drill()
    acks = [{"key": f"k{i}", "id": f"pst_{i}", "t": i * 0.05} for i in range(40)]
    ok = d.analyse(acks, {a["id"]: 1 for a in acks}, {201: 40, 503: 7}, {"DB_UNAVAILABLE": 7}, 10.0, 31.0, 32.5)
    assert ok["ok"] and ok["rto_s"] == 22.5
    bad = d.analyse(acks, {**{a["id"]: 1 for a in acks}, "pst_3": 0, "pst_4": 2}, {201: 40, 500: 1},
                    {"INTERNAL": 1}, 10.0, 90.0, 91.0)
    assert not bad["ok"] and bad["missing"] == ["pst_3"] and bad["duplicates"] == ["pst_4"]
    assert bad["checks"] == {"rpo_zero": False, "exactly_once": False, "no_500": False, "rto_within_target": False}
    j, m, sha = d.evidence({**ok, "at": "2026-12-03T10:00:00+00:00"}, tmp_path)
    assert hashlib.sha256(j.read_bytes()).hexdigest() == sha and sha in m.read_text()
    assert json.loads(j.read_text())["checks"]["rpo_zero"] is True


@pytest.mark.ha_compose
@pytest.mark.skipif(os.environ.get("SP_HA_COMPOSE") != "1", reason="compose HA drill: set SP_HA_COMPOSE=1")
def test_failover_compose(tmp_path):
    d = _drill()
    rc = d.main(["--base-url", os.environ.get("SP_HA_BASE_URL", "http://127.0.0.1:8080"), "--email",
                 os.environ["SP_HA_EMAIL"], "--password", os.environ["SP_HA_PASSWORD"], "--out", str(tmp_path)])
    assert rc == 0, (tmp_path / "ha-drill.md").read_text()
