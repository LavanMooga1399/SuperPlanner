"""S1 API (M10-DESIGN 4, 13.3 M10-DHR-01..10): eDHR assembly at WO receipt with the `dhr` hold, review by
exception, two-step signed release (TOTP), stale detection, post-release versions, deviations and MRP netting."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from m10_helpers import World, make_lot, plant, signature


@pytest.fixture
def world(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)      # assembly on demand only (deterministic)
    w = World(db_url)
    yield w
    w.close()


def _db(w):
    return w.app.state.ctx.db


def _ex(rec, code):
    return [x for x in rec["exceptions"] if x["code"] == code]


def _dispose_all(api, rec, **kw):
    for x in rec["exceptions"]:
        if x["needs_disposition"]:
            body = {"disposition": "accepted", "comment": "Reviewed and accepted: within validated limits."}
            body.update(kw.get(x["code"], {}))
            api.put(f"/dhr/{rec['id']}/exceptions/{x['id']}", body, x["row_version"])
    return api.get(f"/dhr/{rec['id']}")


@pytest.mark.req("M10-DHR-01", "M10-DHR-02")
def test_assembly_hold_time_windows_idempotent(world):
    o = world.owner.api
    p = plant(o)
    x = make_lot(o, p, op10_minutes=135, wait=300)
    holds = o.get("/qa/holds", source="dhr", lot_id=x["lot"]["id"])["items"]
    assert len(holds) == 1 and holds[0]["open"]
    a = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    assert a["number"].startswith("DHR-") and a["version"] == 1 and a["status"] == "assembled"
    assert a["hold_id"] == holds[0]["id"] and a["hold_open"] and a["dhr_required"]
    tw = _ex(a, "DHR_TIME_WINDOW")
    assert len(tw) == 2 and {t["data"]["kind"] for t in tw} == {"duration", "wait"}
    assert all(t["severity"] == "major" and t["needs_disposition"] for t in tw)
    b = o.post("/dhr", {"wo_id": x["wo"]["id"]})                     # the WO resolves to its finished lot
    assert b["id"] == a["id"] and b["content_sha256"] == a["content_sha256"] and b["section_hashes"] == a["section_hashes"]
    live = o.get("/dhr/live", lot_id=x["lot"]["id"])
    assert live["content_sha256"] == a["content_sha256"] and live["status"] == "open"
    ops = a["content"]["operations"]["operations"]
    assert [op["minutes"] for op in ops] == [135.0, 30.0] and ops[0]["wait_minutes"] == 300.0
    assert a["content"]["materials"]["lines"][0]["lot_code"] == "BRL-01"
    assert o.get("/dhr")["total"] == 1 and o.get("/dhr/review-queue")["items"][0]["open_major"] == 2
    sec = o.get(f"/dhr/{a['id']}/sections/operations")
    assert sec["total"] == sum(len(op["events"]) for op in ops) and sec["sha256"] == a["section_hashes"]["operations"]
    # a time window accepted needs a comment of >= 20 characters
    o.err("PUT", f"/dhr/{a['id']}/exceptions/{tw[0]['id']}", 422, "DHR_DISPOSITION",
          json={"disposition": "accepted", "comment": "ok"}, headers={"If-Match": '"1"'})


@pytest.mark.req("M10-DHR-05")
def test_material_hold_disposition_refused(world):
    from superplanner.api.db.models import new_id, utcnow
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.db_models_m2 import MfgInvTransactionRow
    from superplanner.api.mfg.db_models_m7 import MfgLotHoldRow

    o = world.owner.api
    p = plant(o)
    x = make_lot(o, p)
    with owner_scope(world.oid), _db(world).write() as s:            # a hold that was open at issue time
        t = s.execute(select(MfgInvTransactionRow).where(MfgInvTransactionRow.txn_type == "wo_issue")).scalars().first()
        s.add(MfgLotHoldRow(id=new_id("hld_"), lot_id=t.lot_id, serial_id=None, item_id=t.item_id, source="manual",
                            source_id=None, reason="test", placed_by=world.oid,
                            placed_at=t.created_at - timedelta(hours=1), released_by=world.oid,
                            released_at=t.created_at + timedelta(minutes=5), release_signature_id=None,
                            release_note="", row_version=2, created_at=utcnow(), updated_at=utcnow()))
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    mh = _ex(rec, "DHR_MATERIAL_HOLD")
    assert len(mh) == 1 and mh[0]["severity"] == "major" and mh[0]["allowed"] == ["ncr"]
    e = o.err("PUT", f"/dhr/{rec['id']}/exceptions/{mh[0]['id']}", 422, "DHR_DISPOSITION",
              json={"disposition": "accepted", "comment": "accept"}, headers={"If-Match": '"1"'})
    assert e["details"]["allowed"] == ["ncr"]
    # an NCR of another lot is refused (DHR_REF_SCOPE); the lot's own NCR is accepted
    other = o.post("/qa/ncrs", {"title": "Other", "item_id": p["brl"]["id"]})
    o.err("PUT", f"/dhr/{rec['id']}/exceptions/{mh[0]['id']}", 422, "DHR_REF_SCOPE",
          json={"disposition": "ncr", "disposition_ref": other["id"]}, headers={"If-Match": '"1"'})
    ncr = o.post("/qa/ncrs", {"title": "Barrel lot issued while held", "item_id": p["syr"]["id"],
                              "lot_id": x["lot"]["id"]})
    out = o.put(f"/dhr/{rec['id']}/exceptions/{mh[0]['id']}", {"disposition": "ncr", "disposition_ref": ncr["id"]}, 1)
    assert out["disposition"] == "ncr" and out["disposition_ref_number"] == ncr["number"]
    assert o.get(f"/dhr/{rec['id']}")["status"] == "in_review"


@pytest.mark.req("M10-DHR-06")
def test_not_releasable_four_blocking_entries(world):
    from superplanner.api.db.models import new_id, utcnow
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.db_models_m10 import LblPrintJobRow

    o = world.owner.api
    qa = world.member("qa", ["qa_approver"], with_totp=True)
    p = plant(o)
    o.put(f"/items/{p['syr']['id']}/planning", {"dhr_required": True, "ster_cycle_code": "EO-STD"}, 1)
    st = o.get("/plant/qa-settings")
    o.put("/plant/qa-settings", {**{k: v for k, v in st.items() if k != "row_version"}, "dhr_min_yield_pct": 99},
          st["row_version"])
    x = make_lot(o, p, qty=100, good=95)                              # yield 95 % < 99 % (minor)
    o.post("/qa/ncrs", {"title": "Scratch on barrel", "item_id": p["syr"]["id"], "lot_id": x["lot"]["id"]})
    with owner_scope(world.oid), _db(world).write() as s:            # a label job not reconciled (S3 creates them)
        now = utcnow()
        s.add(LblPrintJobRow(id=new_id("lpj_"), number="LP-000001", item_id=p["syr"]["id"], level="each",
                             udi_id="udi_x", lot_id=x["lot"]["id"], wo_id=x["wo"]["id"], template_id="lbt_x", qty=95,
                             serials=None, data={}, data_sha256="0" * 64, output="zpl", target="download",
                             printer_id=None, status="printed", totals={"diff": 0}, recon_explanation=None,
                             reconciled_at=None, row_version=1, created_at=now, updated_at=now))
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    assert {h["source"] for h in o.get("/qa/holds", lot_id=x["lot"]["id"], open="true")["items"]} == {"sterility",
                                                                                                    "dhr"}
    sig = signature(qa, "dhr", rec["id"], "release", "reviewed", totp_code=qa.code())
    e = qa.api.err("POST", f"/dhr/{rec['id']}/release", 409, "DHR_NOT_RELEASABLE",
                   json={"decision": "released", "signature": sig})
    assert sorted(b["code"] for b in e["details"]["blocking"]) == ["EXCEPTION_OPEN", "LABEL_NOT_RECONCILED",
                                                                   "NCR_OPEN", "STERILITY_HOLD"], e
    assert rec["releasable"]["ok"] is False and len(rec["releasable"]["blocking"]) == 4


@pytest.mark.req("M10-DHR-07", "M10-DHR-08")
def test_two_step_release_stale_and_post_release_version(world):
    o = world.owner.api
    a = world.member("anna", ["qa_approver"], with_totp=True)
    b = world.member("bruno", ["qa_engineer"], with_totp=True)
    c = world.member("cara", ["qa_approver"], with_totp=True)
    p = plant(o)
    x = make_lot(o, p, op10_minutes=135)
    o.post("/qa/holds", {"lot_id": x["lot"]["id"], "reason": "Customer complaint review"})   # another hold
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    rec = _dispose_all(o, rec)
    assert rec["releasable"]["ok"], rec["releasable"]
    pend = a.api.post(f"/dhr/{rec['id']}/release", {"decision": "released", "signature": signature(
        a, "dhr", rec["id"], "release", "reviewed", totp_code=a.code())}, 202)
    assert pend["status"] == "pending_signatures" and pend["next_step"]["meanings"] == ["released"]
    a.api.err("POST", f"/dhr/{rec['id']}/release", 409, "ESIG_SAME_SIGNER", json={
        "decision": "released", "signature": signature(a, "dhr", rec["id"], "release", "released",
                                                       totp_code=a.code())})
    # a supervisor correction between preview and release: the stored version is stale
    sig = signature(b, "dhr", rec["id"], "release", "released", totp_code=b.code())
    evs = o.get(f"/dhr/{rec['id']}/sections/operations")["items"]
    done = [e for e in evs if e["type"] == "complete" and e["seq"] == 20][0]
    o.post("/floor/events", {"client_event_id": "m10-corr-1", "wo_operation_id": x["o20"],
                             "event_type": "correct", "corrects_event_id": done["id"], "qty_good": 100,
                             "note": "Count confirmed"}, status=201)
    e = b.api.err("POST", f"/dhr/{rec['id']}/release", 409, "DHR_STALE", json={"decision": "released",
                                                                               "signature": sig})
    assert e["details"]["stored"] == rec["content_sha256"]
    v2 = o.post("/dhr", {"lot_id": x["lot"]["id"], "reason": "Supervisor correction"})
    assert v2["version"] == 2 and v2["number"] == rec["number"] and v2["supersedes_id"] == rec["id"]
    assert all(t["carried"] and t["disposition"] == "accepted" for t in _ex(v2, "DHR_TIME_WINDOW"))
    assert len(_ex(v2, "DHR_CORRECTION")) == 1
    o.err("PUT", f"/dhr/{rec['id']}/exceptions/{rec['exceptions'][0]['id']}", 409, "DHR_SUPERSEDED",
          json={"disposition": "accepted", "comment": "late"}, headers={"If-Match": '"2"'})
    v2 = _dispose_all(o, v2)
    b.api.post(f"/dhr/{v2['id']}/release", {"decision": "released", "signature": signature(
        b, "dhr", v2["id"], "release", "reviewed", totp_code=b.code())}, 202)
    done = c.api.post(f"/dhr/{v2['id']}/release", {"decision": "released", "note": "Reviewed by exception",
                                                   "signature": signature(c, "dhr", v2["id"], "release", "released",
                                                                          totp_code=c.code())}, 200)
    assert done["status"] == "released" and done["decision"] == "released" and not done["hold_open"]
    assert [s["meaning"] for s in done["signatures"]] == ["reviewed", "released"]
    assert {r["kind"] for r in done["renditions"]} >= {"json"}
    open_holds = o.get("/qa/holds", lot_id=x["lot"]["id"], open="true")["items"]
    assert [h["source"] for h in open_holds] == ["manual"]           # other holds untouched
    js = o.req("GET", f"/dhr/{v2['id']}/export", 200, params={"format": "json"})
    import hashlib
    import json

    from superplanner.esig.content import canonical
    doc = json.loads(js.content)
    assert hashlib.sha256(canonical(doc["content"]).encode()).hexdigest() == done["content_sha256"]
    assert js.headers["X-Content-SHA256"] == hashlib.sha256(js.content).hexdigest()
    # M10-DHR-08: a correction after release -> version 3, v2 changed_after_release, stock re-held
    o.post("/floor/events", {"client_event_id": "m10-corr-2", "wo_operation_id": x["o20"],
                             "event_type": "correct", "corrects_event_id": done["content"]["operations"]
                             ["operations"][1]["events"][-1]["id"], "qty_good": 100, "note": "Recount"}, status=201)
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.services import dhr as svc

    with owner_scope(world.oid):
        out = svc.assemble_job_body(world.app.state.ctx, {"params": {"lot_id": x["lot"]["id"],
                                                                      "reason": "floor correction"}})
    assert out["created"] and out["version"] == 3
    v3 = o.get(f"/dhr/{out['record_id']}")
    old = o.get(f"/dhr/{v2['id']}")
    assert old["status"] == "released" and old["changed_after_release"] and old["superseded_by_id"] == v3["id"]
    assert v3["status"] == "assembled" and len(_ex(v3, "DHR_POST_RELEASE")) == 1 and v3["hold_open"]
    assert all(t["carried"] for t in _ex(v3, "DHR_TIME_WINDOW"))
    assert any(n["kind"] == "dhr_changed" for n in o.get("/notifications")["items"])


@pytest.mark.req("M10-DHR-09")
def test_deviation_signed_and_out_of_scope_qty(world):
    o = world.owner.api
    e = world.member("eng", ["qa_engineer"])
    ap = world.member("appr", ["qa_approver"])
    p = plant(o)
    dev = e.api.post("/deviations", {"kind": "planned", "title": "Alternate plunger resin lot",
                                     "scope": {"item_ids": [p["syr"]["id"]], "max_qty": 50,
                                               "valid_from": (date.today() - timedelta(days=3)).isoformat()},
                                     "risk": {"severity": 2, "occurrence": 2, "rationale": "Same resin family"}})
    assert dev["number"].startswith("DEV-") and dev["status"] == "draft" and dev["risk_score"] == 4
    pend = e.api.post(f"/deviations/{dev['id']}/approve", {"signature": signature(
        e, "deviation", dev["id"], "approve", "reviewed")}, 202)
    assert pend["status"] == "pending_signatures"
    dev = ap.api.post(f"/deviations/{dev['id']}/approve", {"signature": signature(
        ap, "deviation", dev["id"], "approve", "approved")}, 200)
    assert dev["status"] == "approved" and len(dev["signatures"]) == 2
    x = make_lot(o, p, qty=100)                                       # 100 > max 50 -> out of scope (major)
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    d = _ex(rec, "DHR_DEVIATION")
    assert len(d) == 1 and d[0]["severity"] == "major" and d[0]["data"]["scope_issue"] == "qty"
    out = o.put(f"/dhr/{rec['id']}/exceptions/{d[0]['id']}", {"disposition": "deviation",
                                                              "disposition_ref": dev["id"]}, 1)
    assert out["disposition_ref_number"] == dev["number"]
    closed = o.post(f"/deviations/{dev['id']}/close", {"outcome": "Resin lot used up"}, 200, version=dev["row_version"])
    assert closed["status"] == "closed" and closed["used_qty"] == 100


@pytest.mark.req("M10-DHR-10")
def test_mrp_nets_dhr_held_lot_at_receipt_plus_review_days(world):
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg import repo_m2
    from superplanner.api.mfg.services.m8mrp import release_balances

    o = world.owner.api
    p = plant(o)
    x = make_lot(o, p, qty=100)
    st = o.get("/plant/qa-settings")
    o.put("/plant/qa-settings", {**{k: v for k, v in st.items() if k != "row_version"}, "dhr_review_days": 3},
          st["row_version"])
    with owner_scope(world.oid), _db(world).read() as s:
        snap = repo_m2.load_mrp_snapshot(s, date.today())
        keep, sup = release_balances(s, snap)
    held = [r for r in sup if r.item_id == p["syr"]["id"]]
    assert len(held) == 1 and held[0].qty == 100 and "eDHR" in held[0].label
    assert held[0].avail_date == date.fromisoformat(x["lot"]["received_on"]) + timedelta(days=3)
    assert not [b for b in keep if b.lot_id == x["lot"]["id"]]
