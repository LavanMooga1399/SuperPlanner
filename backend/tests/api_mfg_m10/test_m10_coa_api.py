"""S4 API (M10-DESIGN 6, M10-COA-01..03): customer agreements, CoA gated by the released DHR and the customer spec,
signed CoA with frozen PDF, batch pack zip with a verifiable manifest."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile

import pytest

from m10_helpers import World, make_lot, plant, signature


@pytest.fixture
def world(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)
    w = World(db_url)
    yield w
    w.close()


def _inspect(o, p, lot, values):
    sc = o.post("/qa/schemes", {"code": "FIX3", "name": "Fixed 3", "kind": "fixed", "fixed_n": 3})
    sc = o.post(f"/qa/schemes/{sc['id']}/approve", {}, status=200)
    pl = o.post("/qa/plans", {"name": "Final", "item_id": p["syr"]["id"], "scope": "final", "scheme_id": sc["id"],
                              "characteristics": [{"seq": 10, "code": "GLIDE", "name": "Glide force",
                                                   "kind": "variable", "severity": "major", "lsl": 2.0, "usl": 5.0,
                                                   "nominal": 3.5, "unit": "N"}]})
    pl = o.post(f"/qa/plans/{pl['id']}/approve", {}, status=200)
    il = o.post("/qa/inspection-lots", {"plan_id": pl["id"], "lot_id": lot["id"], "lot_size": 100})
    cid = il["characteristics"][0]["id"]
    o.req("POST", f"/qa/inspection-lots/{il['id']}/results", 200, json={"client_batch_id": "r1", "results": [
        {"characteristic_id": cid, "sample_no": i, "value": v} for i, v in enumerate(values, start=1)]})
    o.post(f"/qa/inspection-lots/{il['id']}/decision", {"decision": "accept"}, 200)


def _agreement(o, qa, p, usl=None, docs=("coa", "coc", "ster_cert", "genealogy", "dhr_full")):
    ch = {"code": "GLIDE", "label": "Glide force", "label_fr": "Force de glissement", "report": "value"}
    if usl is not None:
        ch["spec"] = {"lsl": 2.0, "usl": usl, "unit": "N"}
    ag = o.post("/qa/agreements", {"customer": "Example Health Supply", "title": "Syringes CoA",
                                   "item_ids": [p["syr"]["id"]], "coa": {"characteristics": [ch],
                                                                        "statement": "Conforms to the agreement."},
                                   "pack": {"documents": list(docs)}})
    o.err("POST", f"/qa/agreements/{ag['id']}/approve", 422, "ESIG_REQUIRED", json={})
    return qa.api.req("POST", f"/qa/agreements/{ag['id']}/approve", 200, json={"signature": signature(
        qa, "customer_agreement", ag["id"], "approve", "approved")}).json()


@pytest.mark.req("M10-COA-01", "M10-COA-02", "M10-COA-03")
def test_coa_gates_signed_pdf_and_batch_pack(world):
    from superplanner.render.pdf import text_of

    o = world.owner.api
    eng = world.member("anna", ["qa_engineer"], with_totp=True)
    qa = world.member("bruno", ["qa_approver"], with_totp=True)
    p = plant(o)
    x = make_lot(o, p)
    lot = x["lot"]
    _inspect(o, p, lot, [4.1, 4.2, 4.3])
    strict = _agreement(o, qa, p, usl=4.0)
    plain = _agreement(o, qa, p)
    assert plain["status"] == "approved" and plain["number"].startswith("QA-AG-")
    # M10-COA-01
    o.err("POST", "/coa", 409, "COA_DHR_NOT_RELEASED", json={"lot_id": lot["id"], "agreement_id": plain["id"]})
    rec = o.post("/dhr", {"lot_id": lot["id"]})
    for e in rec["exceptions"]:
        if e["needs_disposition"]:
            o.put(f"/dhr/{rec['id']}/exceptions/{e['id']}", {"disposition": "accepted", "comment":
                                                             "Reviewed and accepted: within validated limits."},
                  e["row_version"])
    eng.api.post(f"/dhr/{rec['id']}/release", {"decision": "released", "signature": signature(
        eng, "dhr", rec["id"], "release", "reviewed", totp_code=eng.code())}, 202)
    qa.api.post(f"/dhr/{rec['id']}/release", {"decision": "released", "signature": signature(
        qa, "dhr", rec["id"], "release", "released", totp_code=qa.code())}, 200)
    # M10-COA-02: mean 4.2 N against the customer's usl 4.0
    e = o.err("POST", "/coa", 409, "COA_OUT_OF_SPEC", json={"lot_id": lot["id"], "agreement_id": strict["id"]})
    assert e["details"]["lines"][0]["code"] == "GLIDE" and e["details"]["lines"][0]["spec_source"] == "customer"
    c = o.post("/coa", {"lot_id": lot["id"], "agreement_id": plain["id"]})
    line = c["content"]["lines"][0]
    assert c["status"] == "draft" and line["conforms"] and line["spec_source"] == "plan" and line["n"] == 3
    assert abs(line["mean"] - 4.2) < 1e-9 and c["dhr_number"] == rec["number"]
    c = qa.api.req("POST", f"/coa/{c['id']}/approve", 200, json={"signature": signature(
        qa, "coa", c["id"], "approve", "approved")}).json()
    assert c["status"] == "approved" and c["rendition"]["kind"] == "pdf"
    pdf = o.req("GET", f"/coa/{c['id']}/export", 200, params={"format": "pdf"}).content
    sg = c["signatures"][0]
    assert f"Approved by {sg['signer_legal_name']} ({sg['signer_username']})" in text_of(pdf)
    # M10-COA-03: batch pack
    pk = o.post("/batch-packs", {"agreement_id": plain["id"], "lot_ids": [lot["id"]]}, status=202)
    for _ in range(150):
        pk = o.get(f"/batch-packs/{pk['id']}")
        if pk["status"] != "building":
            break
        time.sleep(0.2)
    assert pk["status"] == "ready", pk
    z = o.req("GET", f"/batch-packs/{pk['id']}/download", 200).content
    zf = zipfile.ZipFile(io.BytesIO(z))
    man = zf.read("manifest.json")
    assert zf.read("manifest.json.sha256").decode().split()[0] == hashlib.sha256(man).hexdigest() \
        == pk["manifest_sha256"]
    m = json.loads(man)
    assert {f["kind"] for f in m["files"]} == {"coa", "coc", "ster_cert", "genealogy", "dhr_full"}
    for f in m["files"]:
        assert hashlib.sha256(zf.read(f["name"])).hexdigest() == f["sha256"]
    coa_pdf = next(f["name"] for f in m["files"] if f["kind"] == "coa")
    assert zf.read(coa_pdf) == pdf
    assert {r["type"] for r in m["records"]} == {"dhr", "coa"} and any(s["meaning"] == "released"
                                                                       for s in m["signatures"])
