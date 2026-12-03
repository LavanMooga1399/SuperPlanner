"""S3 API (M10-DESIGN 7, M10-UDI-06, M10-LBL-01..05): UDI device records, label templates approved through a
signed ECO (`eco.approve_label`), print jobs, ZPL output, reprints, verification scans, reconciliation."""

from __future__ import annotations

from datetime import date

import pytest

from m10_helpers import World, make_lot, plant, signature

GS = "\x1d"
GTIN = "09521234500018"
TPL = {"code": "SYR-EACH", "name": "Syringe each", "level": "each", "width_mm": 60, "height_mm": 40, "dpi": 300,
       "languages": ["en"], "elements": [
           {"kind": "field", "x_mm": 2, "y_mm": 2, "font_pt": 8, "field": "item.name"},
           {"kind": "barcode", "x_mm": 2, "y_mm": 8, "barcode": {"symbology": "gs1_datamatrix", "module_mm": 0.5,
                                                                 "ais": ["01", "17", "10"]}},
           {"kind": "barcode", "x_mm": 2, "y_mm": 24, "h_mm": 8,
            "barcode": {"symbology": "gs1_128", "module_mm": 0.25, "ais": ["01", "17", "10"]}}]}


@pytest.fixture
def world(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)
    w = World(db_url)
    yield w
    w.close()


def _put(o, path, body):
    return o.req("PUT", path, 200, json=body).json()


def _approve_eco(w, o, appr, qa, doc_id):
    cr = o.post("/eco", {"title": "Label", "effectivity": {"mode": "date", "date": date.today().isoformat()}})
    cr = o.post(f"/eco/{cr['id']}/items", {"doc_type": "label", "doc_id": doc_id})
    assert o.get(f"/labels/templates/{doc_id}")["status"] == "in_change"
    cr = o.post(f"/eco/{cr['id']}/submit", {}, status=200, version=cr["row_version"])
    e = appr.api.err("POST", f"/eco/{cr['id']}/approve", 422, "ESIG_REQUIRED", json={})
    assert e["details"]["preview"]["next_step"]["roles"] == ["approver"]
    pend = appr.api.req("POST", f"/eco/{cr['id']}/approve", 202, json={"signature": signature(
        appr, "eco", cr["id"], "approve_label", "reviewed")}).json()
    assert pend["status"] == "pending_signatures"
    qa.api.req("POST", f"/eco/{cr['id']}/approve", 200, json={"signature": signature(
        qa, "eco", cr["id"], "approve_label", "approved")})
    cr = o.get(f"/eco/{cr['id']}")
    return o.post(f"/eco/{cr['id']}/implement", {}, status=200, version=cr["row_version"])


def _setup(w):
    o = w.owner.api
    appr = w.member("appr", ["approver"])
    qa = w.member("qa", ["qa_approver"])
    p = plant(o)
    o.put(f"/items/{p['syr']['id']}/packaging", {"levels": [{"level": "each", "code": "EA", "qty_base": 1}]}, 1)
    pk = o.get(f"/items/{p['syr']['id']}/packaging")["levels"][0]
    o.err("PUT", "/udi/devices", 422, "UDI_GTIN_CHECK", json={"packaging_id": pk["id"], "gtin": "09521234500019"})
    u = _put(o, "/udi/devices", {"packaging_id": pk["id"], "gtin": GTIN, "attrs": {"brand": "Syringe",
                                                                                 "version_model": "SYR-3"}})
    assert u["status"] == "draft" and o.get(f"/items/{p['syr']['id']}/packaging")["levels"][0]["gtin"] == GTIN
    o.err("POST", f"/udi/devices/{u['id']}/approve", 422, "ESIG_REQUIRED", json={})
    u = qa.api.req("POST", f"/udi/devices/{u['id']}/approve", 200, json={"signature": signature(
        qa, "udi_device", u["id"], "approve", "approved")}).json()
    assert u["status"] == "approved"
    t1 = o.post("/labels/templates", TPL, status=201)
    _put(o, "/labels/assignments", {"rows": [{"item_id": p["syr"]["id"], "level": "each",
                                            "template_code": "SYR-EACH"}]})
    return o, appr, qa, p, u, pk, t1


def _job(o, p, lot, qty=1000):
    return o.post("/labels/jobs", {"item_id": p["syr"]["id"], "level": "each", "lot_id": lot["id"], "qty": qty,
                                   "output": "zpl"}, status=201)


@pytest.mark.req("M10-LBL-01", "M10-LBL-02", "M10-LBL-04", "M10-LBL-05", "M10-UDI-06")
def test_template_eco_job_reprint_reconcile_and_gtin_lock(world):
    o, appr, qa, p, u, pk, t1 = _setup(world)
    x = make_lot(o, p)
    lot = x["lot"]
    o.err("POST", "/labels/jobs", 422, "LBL_NO_APPROVED_TEMPLATE", json={
        "item_id": p["syr"]["id"], "level": "each", "lot_id": lot["id"], "qty": 10})
    _approve_eco(world, o, appr, qa, t1["id"])
    assert o.get(f"/labels/templates/{t1['id']}")["status"] == "approved"
    j1 = _job(o, p, lot)
    assert j1["status"] == "issued" and j1["template_version"] == 1 and j1["totals"]["issued"] == 1000
    # M10-LBL-01: v2 through a second ECO; v1 obsolete, the earlier job keeps v1
    t2 = o.post(f"/labels/templates/{t1['id']}/new-version", {}, status=201)
    assert t2["version"] == 2 and t2["status"] == "draft"
    _approve_eco(world, o, appr, qa, t2["id"])
    assert o.get(f"/labels/templates/{t1['id']}")["status"] == "obsolete"
    assert o.get(f"/labels/templates/{t2['id']}")["status"] == "approved"
    assert o.get(f"/labels/jobs/{j1['id']}")["template_version"] == 1
    # M10-LBL-05: ZPL output with the GS1 element string
    out = o.req("GET", f"/labels/jobs/{j1['id']}/output", 200)
    z = out.text
    es = j1["element_string"]
    assert es.startswith("01" + GTIN + "17") and "10" + lot["lot_code"] in es
    assert "^BXN,6,200,,,,_^FD_1" + es.replace(GS, "_1") + "^FS" in z and "^BCN,94,Y,N,N^FD>;>8" in z
    assert "^PQ1000" in z
    # M10-LBL-02: printed 1000 + reprint 2, used 990, destroyed 9, retained 2 -> diff 1
    o.post(f"/labels/jobs/{j1['id']}/events", {"kind": "printed", "qty": 1000, "client_event_id": "e1"}, status=200)
    o.err("GET", f"/labels/jobs/{j1['id']}/output", 422, "VALIDATION_ERROR")
    o.req("GET", f"/labels/jobs/{j1['id']}/output", 200, params={"reprint_reason": "Smudged", "qty": 2})
    for k, n in (("used", 990), ("destroyed", 9), ("retained", 2)):
        j = o.post(f"/labels/jobs/{j1['id']}/events", {"kind": k, "qty": n, "client_event_id": f"e-{k}"},
                   status=200)
    assert j["totals"] == {"issued": 1000, "printed": 1000, "reprinted": 2, "used": 990, "destroyed": 9,
                           "retained": 2, "diff": 1}
    # M10-UDI-06: the GTIN is locked once labels were printed
    o.err("PUT", "/udi/devices", 409, "UDI_GTIN_IN_USE", json={"packaging_id": pk["id"], "gtin": "09521234500025"})
    # M10-LBL-04: reconcile needs first and last match scans
    scan = "]d2" + es
    v = o.post(f"/labels/jobs/{j1['id']}/verify", {"scan": scan, "position": "first", "client_event_id": "v1"},
               status=200)
    assert v["result"] == "match"
    o.err("POST", f"/labels/jobs/{j1['id']}/reconcile", 409, "LBL_VERIFY_REQUIRED", json={})
    o.post(f"/labels/jobs/{j1['id']}/verify", {"scan": scan, "position": "last", "client_event_id": "v2"},
           status=200)
    o.err("POST", f"/labels/jobs/{j1['id']}/reconcile", 422, "LBL_RECON_EXPLANATION", json={})
    e = o.err("POST", f"/labels/jobs/{j1['id']}/reconcile", 422, "ESIG_REQUIRED",
              json={"explanation": "One label lost on the line"})
    assert e["details"]["preview"]["next_step"]["meanings"] == ["verified"]
    o.post(f"/labels/jobs/{j1['id']}/events", {"kind": "destroyed", "qty": 1, "client_event_id": "e-d2"},
           status=200)
    done = o.post(f"/labels/jobs/{j1['id']}/reconcile", {}, status=200)
    assert done["status"] == "reconciled" and done["totals"]["diff"] == 0
    # replays are idempotent
    again = o.post(f"/labels/jobs/{j1['id']}/events", {"kind": "destroyed", "qty": 1, "client_event_id": "e-d2"},
                   status=200)
    assert again["totals"]["diff"] == 0
    # M10-UDI-07 through the API: GUDID export job, errors listed, file produced
    import time

    ex = o.post("/udi/exports", {"kind": "gudid", "format": "csv"}, status=202)
    for _ in range(100):
        ex = o.get(f"/udi/exports/{ex['id']}")
        if ex["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)
    assert ex["status"] == "completed" and ex["result"]["rows"] == 1
    assert {e["element"] for e in ex["result"]["errors"]} == {"GMDN Code"}
    f = o.req("GET", f"/udi/exports/{ex['id']}/download", 200)
    assert f.text.startswith("# rule_version=gudid-2026.1") and GTIN in f.text


@pytest.mark.req("M10-LBL-03")
def test_verify_mismatch_blocks_job(world):
    o, appr, qa, p, u, pk, t1 = _setup(world)
    _approve_eco(world, o, appr, qa, t1["id"])
    x = make_lot(o, p)
    j = _job(o, p, x["lot"], qty=50)
    o.post(f"/labels/jobs/{j['id']}/events", {"kind": "printed", "qty": 50, "client_event_id": "p1"}, status=200)
    wrong = j["element_string"].replace("10" + x["lot"]["lot_code"], "10" + x["lot"]["lot_code"] + "X")
    v = o.post(f"/labels/jobs/{j['id']}/verify", {"scan": wrong, "position": "first", "client_event_id": "v1"},
               status=200)
    assert v["result"] == "mismatch" and set(v["mismatch"]) == {"lot"} and v["job"]["status"] == "blocked"
    o.err("GET", f"/labels/jobs/{j['id']}/output", 409, "LBL_JOB_BLOCKED", params={"reprint_reason": "x"})
    o.err("POST", f"/labels/jobs/{j['id']}/reconcile", 409, "LBL_JOB_BLOCKED", json={})
    # the DHR of the lot shows the open label job
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    assert any(e["code"] == "DHR_LABEL_RECON" for e in rec["exceptions"])
    # dashboard tiles and the D1 search / sort
    tiles = o.get("/dashboard")["tiles"]
    assert tiles["dhr_queue"]["value"] == 1 and tiles["label_recon_open"]["value"] == 1
    assert tiles["label_recon_open"]["status"] == "alert" and tiles["label_recon_open"]["details"]["blocked"] == 1
    assert [r["id"] for r in o.get("/dhr", q=x["lot"]["lot_code"].lower())["items"]] == [rec["id"]]
    assert [r["id"] for r in o.get("/dhr", q="SYR-3ML", sort="-item")["items"]] == [rec["id"]]
    assert o.get("/dhr", q="nothing-like-this")["total"] == 0
    ok = o.post(f"/labels/jobs/{j['id']}/events", {"kind": "unblock", "reason": "Wrong labels destroyed",
                                                   "client_event_id": "u1"}, status=200)
    assert ok["status"] == "printed" and ok["verify"]["mismatches"] == 1
    svg = o.req("GET", f"/labels/templates/{t1['id']}/preview.svg", 200, params={"item_id": p["syr"]["id"],
                                                                                 "lot_id": x["lot"]["id"]})
    assert svg.headers["content-type"].startswith("image/svg+xml") and "SPECIMEN" in svg.text
