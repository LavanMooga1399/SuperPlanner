"""M10-DESIGN 4.2 / 13.3: exception rules on assembled content (pure), deterministic hashes, deviation scope."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from superplanner.dhr.assemble import assemble, ranges
from superplanner.dhr.exceptions import Rules, allowed, evaluate
from superplanner.qa.deviation import scope_check

ITEM = {"id": "itm_1", "part_number": "SYR-3ML-LL"}


def sections(**over):
    base = {
        "header": {"item": ITEM, "wos": [{"id": "wko_1", "number": "WO-000001", "release_override": None}],
                   "qty_started": 100.0, "qty_good": 100.0, "sterile": False},
        "materials": {"lines": [], "possible_edges": 0},
        "operations": {"operations": []}, "equipment": {"equipment": []},
        "inspections": {"lots": [], "corrections": []}, "nonconformance": {"ncrs": [], "deviations": []},
        "sterilisation": {"required": False, "loads": []}, "labels": {"jobs": []},
        "serials": {"count": 0, "ranges": [], "list_sha256": ""},
        "genealogy": {"backward": [], "forward": [], "possible_items": []}, "holds": {"holds": []}}
    for k, v in over.items():
        base[k] = v
    return base


def op(**kw):
    o = {"id": "wop_1", "wo_number": "WO-000001", "seq": 10, "name": "Assembly", "status": "completed",
         "minutes": 60.0, "max_minutes": None, "wait_minutes": None, "max_wait_minutes": None, "qty_in": None,
         "qty_good": 100.0, "qty_scrap": 0.0, "qty_rework": 0.0, "qty_nc": 0.0, "events": []}
    o.update(kw)
    return o


def codes(exc):
    return sorted((x["code"], x["severity"]) for x in exc)


@pytest.mark.req("M10-DHR-01")
def test_assemble_twice_identical_hashes():
    sec = sections(operations={"operations": [op(minutes=135.0, max_minutes=120)]})
    a = assemble(copy.deepcopy(sec), Rules())
    b = assemble(copy.deepcopy(sec), Rules())
    assert a[2] == b[2] and a[1] == b[1] and len(a[2]) == 64
    assert set(a[1]) == {"header", "materials", "operations", "equipment", "inspections", "nonconformance",
                         "sterilisation", "labels", "serials", "genealogy", "holds", "review"}
    sec["operations"]["operations"][0]["qty_good"] = 99.0
    c = assemble(sec, Rules())
    assert c[2] != a[2] and c[1]["operations"] != a[1]["operations"] and c[1]["header"] == a[1]["header"]


@pytest.mark.req("M10-DHR-02")
def test_time_windows_duration_and_wait():
    exc = evaluate(sections(operations={"operations": [
        op(minutes=135.0, max_minutes=120, wait_minutes=300.0, max_wait_minutes=240)]}), Rules())
    tw = [x for x in exc if x["code"] == "DHR_TIME_WINDOW"]
    assert len(tw) == 2 and all(x["severity"] == "major" for x in tw)
    assert {x["data"]["kind"] for x in tw} == {"duration", "wait"}
    assert allowed("DHR_TIME_WINDOW", "major") == ["accepted", "deviation", "ncr"]


@pytest.mark.req("M10-DHR-03")
def test_yield_below_minimum():
    exc = evaluate(sections(header={"item": ITEM, "wos": [], "qty_started": 10_000.0, "qty_good": 9_400.0}),
                   Rules(min_yield_pct=95))
    assert codes(exc) == [("DHR_YIELD", "minor")] and exc[0]["data"]["yield_pct"] == 94.0
    assert evaluate(sections(header={"item": ITEM, "wos": [], "qty_started": 10_000.0, "qty_good": 9_400.0}),
                    Rules(min_yield_pct=None)) == []


@pytest.mark.req("M10-DHR-04")
def test_late_entry():
    ev = {"id": "fev_1", "type": "report", "event_at": "2026-11-20T08:00:00.000000Z",
          "recorded_at": "2026-11-21T14:00:00.000000Z", "forced": None, "note": ""}
    exc = evaluate(sections(operations={"operations": [op(events=[ev])]}), Rules(late_entry_hours=24))
    assert codes(exc) == [("DHR_LATE_ENTRY", "minor")] and exc[0]["data"]["hours"] == 30.0
    assert evaluate(sections(operations={"operations": [op(events=[ev])]}), Rules(late_entry_hours=36)) == []


@pytest.mark.req("M10-DHR-05")
def test_material_issued_while_held_is_major_ncr_only():
    m = {"txn_id": "itx_1", "item": {"id": "itm_2", "part_number": "BRL-3ML"}, "lot_id": "lot_2",
         "lot_code": "BRL-01", "held_at_issue": True, "incoming": None}
    exc = evaluate(sections(materials={"lines": [m], "possible_edges": 0}), Rules())
    assert codes(exc) == [("DHR_MATERIAL_HOLD", "major")]
    assert allowed("DHR_MATERIAL_HOLD", "major") == ["ncr"]          # `accepted` is refused (DHR_DISPOSITION)


def test_other_rules_and_fingerprints():
    sec = sections(
        nonconformance={"ncrs": [{"id": "ncr_1", "number": "NCR-000001", "status": "open", "title": "x"}],
                        "deviations": [{"id": "dev_1", "number": "DEV-000001", "kind": "planned",
                                        "status": "approved", "in_scope": True}]},
        operations={"operations": [op(qty_in=100.0, qty_good=95.0, events=[
            {"id": "fev_2", "type": "correct", "event_at": None, "recorded_at": None, "forced": None, "note": ""},
            {"id": "fev_3", "type": "complete", "event_at": None, "recorded_at": None, "forced": "short kit",
             "note": ""}])]},
        equipment={"equipment": [{"id": "eqp_1", "code": "FG-07", "valid": False, "use_date": "2026-11-20"}]},
        genealogy={"backward": [], "forward": [], "possible_items": [{"item_id": "itm_4", "part_number": "PLG",
                                                                       "edges": 2}]},
        sterilisation={"required": True, "cycle_code": "EO", "hold_open": False,
                       "loads": [{"id": "stl_1", "number": "SL-1", "status": "failed", "cycle_code": "EO"}]},
        labels={"jobs": [{"id": "lpj_1", "number": "LP-1", "status": "printed", "totals": {"diff": 1},
                          "verify": {"mismatches": 1}}]})
    exc = evaluate(sec, Rules())
    assert codes(exc) == sorted([
        ("DHR_NCR", "major"), ("DHR_DEVIATION", "info"), ("DHR_CORRECTION", "minor"), ("DHR_OVERRIDE", "minor"),
        ("DHR_QTY_BALANCE", "major"), ("DHR_CAL", "major"), ("DHR_GENEALOGY_POSSIBLE", "info"),
        ("DHR_STER", "major"), ("DHR_LABEL_RECON", "major")])
    # the NCR fingerprint does not depend on its status (the disposition carries over when it closes)
    sec2 = copy.deepcopy(sec)
    sec2["nonconformance"]["ncrs"][0]["status"] = "closed"
    fp = {x["code"]: x["fingerprint"] for x in exc}
    fp2 = {x["code"]: x["fingerprint"] for x in evaluate(sec2, Rules())}
    assert fp["DHR_NCR"] == fp2["DHR_NCR"]
    post = evaluate(sections(), Rules(), {"id": "dhr_1", "number": "DHR-000001", "version": 1})
    assert codes(post) == [("DHR_POST_RELEASE", "major")]


@pytest.mark.req("M10-DHR-09")
def test_deviation_scope_qty():
    sc = {"item_ids": ["itm_1"], "max_qty": 5000, "valid_from": "2026-11-01", "valid_to": "2026-12-31"}
    assert scope_check(sc, "itm_1", ["lot_1"], [], [date(2026, 11, 20)], 4800.0) == (True, None)
    assert scope_check(sc, "itm_1", ["lot_1"], [], [date(2026, 11, 20)], 6000.0) == (False, "qty")
    assert scope_check(sc, "itm_1", ["lot_1"], [], [date(2027, 1, 2)], 10.0) == (False, "window")
    exc = evaluate(sections(nonconformance={"ncrs": [], "deviations": [
        {"id": "dev_1", "number": "DEV-000001", "kind": "planned", "status": "approved", "in_scope": False,
         "scope_issue": "qty"}]}), Rules())
    assert codes(exc) == [("DHR_DEVIATION", "major")] and "out of scope" in exc[0]["message"]


def test_serial_ranges():
    assert ranges(["SN0003", "SN0001", "SN0002", "SN0007", "X"]) == [["SN0001", "SN0003"], ["SN0007", "SN0007"],
                                                                     ["X", "X"]]
