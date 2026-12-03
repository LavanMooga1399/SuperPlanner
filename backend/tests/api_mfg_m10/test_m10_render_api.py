"""S2 API (M10-DESIGN 5, M10-RND-01/03): the frozen PDF rendition of a released DHR, byte-identical re-render,
signature manifestation in the PDF text, JSON export hash."""

from __future__ import annotations

import hashlib
import json

import pytest

from m10_helpers import World, make_lot, plant, signature


@pytest.fixture
def world(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)
    w = World(db_url)
    yield w
    w.close()


@pytest.mark.req("M10-RND-01", "M10-RND-03")
def test_released_dhr_pdf_frozen_and_reproducible(world):
    from superplanner.esig.content import canonical
    from superplanner.render.pdf import text_of

    o = world.owner.api
    a = world.member("anna", ["qa_engineer"], with_totp=True)
    b = world.member("bruno", ["qa_approver"], with_totp=True)
    p = plant(o)
    x = make_lot(o, p)
    rec = o.post("/dhr", {"lot_id": x["lot"]["id"]})
    for e in rec["exceptions"]:
        if e["needs_disposition"]:
            o.put(f"/dhr/{rec['id']}/exceptions/{e['id']}",
                  {"disposition": "accepted", "comment": "Reviewed and accepted: within validated limits."},
                  e["row_version"])
    a.api.post(f"/dhr/{rec['id']}/release", {"decision": "released", "signature": signature(
        a, "dhr", rec["id"], "release", "reviewed", totp_code=a.code())}, 202)
    done = b.api.post(f"/dhr/{rec['id']}/release", {"decision": "released", "signature": signature(
        b, "dhr", rec["id"], "release", "released", totp_code=b.code())}, 200)
    kinds = {r["kind"] for r in done["renditions"]}
    assert kinds >= {"json", "pdf"} and done["renderer_version"] == "sp-pdf/1"
    p1 = o.req("GET", f"/dhr/{rec['id']}/export", 200, params={"format": "pdf"})
    p2 = o.req("GET", f"/dhr/{rec['id']}/export", 200, params={"format": "pdf"})
    assert p1.content == p2.content and p1.content.startswith(b"%PDF-1.7")
    assert p1.headers["X-Content-SHA256"] == hashlib.sha256(p1.content).hexdigest()
    # a fresh render equals the frozen rendition (deterministic writer)
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.db_models_m10 import DhrRecordRow
    from superplanner.api.mfg.services.dhr_render import render_pdf

    with owner_scope(world.oid), world.app.state.ctx.db.read() as s:
        fresh, warns = render_pdf(s, s.get(DhrRecordRow, rec["id"]))
    assert fresh == p1.content and warns == []
    txt = text_of(p1.content)
    for sg in done["signatures"]:
        assert f"by {sg['signer_legal_name']} ({sg['signer_username']}) on {sg['signed_at_local']}" in txt
    assert done["number"] in txt and done["content_sha256"][:12] in txt
    js = o.req("GET", f"/dhr/{rec['id']}/export", 200, params={"format": "json"})
    doc = json.loads(js.content)
    assert hashlib.sha256(canonical(doc["content"]).encode()).hexdigest() == done["content_sha256"]
