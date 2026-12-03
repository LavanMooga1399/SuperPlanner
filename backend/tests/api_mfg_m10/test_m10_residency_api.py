"""S5 enterprise (M10-DESIGN 9.1/9.3, M10-ENT-01..03): residency per organisation, the assistant switch of Part 11
plants, cross-region outbound endpoints, readiness report and the organisation audit view."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from m10_helpers import World, signature

EPS = {"archive": "ca", "backup": "ca", "smtp": "ca", "logs": "ca", "ai": "us"}


@pytest.mark.req("M10-ENT-01")
def test_org_of_other_region_refused_and_org_audit(db_url):
    from apimfgm2_helpers import V1, Api, acc_app, sign_up  # type: ignore[import-not-found]
    from superplanner.orgs import residency

    app = acc_app(db_url, org_self_service=True, sp_region="ca", sp_region_endpoints=EPS)
    with TestClient(app):
        admin = sign_up(app, "admin@res.example")
        org = admin.post(f"{V1}/orgs", json={"name": "Res", "slug": "res-ca"}).json()
        assert org["data_region"] == "ca"
        pl = admin.post(f"{V1}/orgs/{org['id']}/plants", json={"code": "QC", "name": "Quebec"}).json()
        api = Api(admin, pl["plant_owner_id"])
        api.item("RES-1")
        rep = admin.get(f"{V1}/orgs/{org['id']}/residency").json()
        assert rep["data_region"] == "ca" and rep["deployment_region"] == "ca"
        audit = admin.get(f"{V1}/orgs/{org['id']}/audit").json()
        assert audit["total"] >= 1 and any(r["entity_type"].endswith("item") for r in audit["items"])
        uid = admin.get(f"{V1}/auth/session").json()["user"]["id"]
        assert uid in audit["people"]
        ready = admin.get(f"{V1}/health/ready").json()
        assert ready["residency"] == {"ok": True, "enforced": True, "region": "ca", "mismatches": []}
        with app.state.ctx.db.engine.begin() as c:
            c.execute(text("UPDATE orgs SET data_region = 'us' WHERE id = :i"), {"i": org["id"]})
        residency._PLANT_REGION.clear()
        api.err("GET", "/items", 409, "RESIDENCY_REGION")


def _assistant(w):
    with w.app.state.ctx.db.engine.begin() as c:
        return c.execute(text("SELECT assistant_enabled FROM mfg_plant WHERE owner_id = :o"), {"o": w.oid}).scalar()


@pytest.mark.req("M10-ENT-02")
def test_part11_plant_assistant_off_until_signed(db_url):
    w = World(db_url, sp_region="ca", sp_region_endpoints=EPS)
    try:
        o = w.owner.api
        o.item("RES-ITEM")                                 # the plant row exists
        w.part11_on()
        pa = w.member("pat", ["plant_admin"], with_totp=True)
        assert _assistant(w) is False
        o.err("PUT", "/plant/assistant", 409, "RESIDENCY_ASSISTANT",
              json={"assistant_enabled": True, "assistant_allow_whatif": True})
        o.err("POST", "/plant/assistant-on", 422, "ESIG_REQUIRED", json={})
        out = pa.api.req("POST", "/plant/assistant-on", 200, json={"signature": signature(
            pa, "plant", "plant", "assistant_on", "approved", totp_code=pa.code())}).json()
        assert out["assistant_enabled"] is True and out["signature_id"]
        assert _assistant(w) is True
    finally:
        w.close()


@pytest.mark.req("M10-ENT-03")
def test_cross_region_endpoint_refused_until_signed(db_url):
    from apimfgm2_helpers import V1  # type: ignore[import-not-found]
    from superplanner.api.db.ownership import owner_scope
    from superplanner.api.mfg.services import integration

    w = World(db_url, sp_region="ca", sp_region_endpoints=EPS, integration_allow_private_targets=True)
    try:
        pa = w.owner
        w.totp(pa)
        w.enroll(pa, "Olivier Owner")
        pa.api.item("RES-ITEM")
        c = w.owner.client
        ep = c.post(f"{V1}/integration/endpoints", json={"name": "US ERP", "url": "https://127.0.0.1/hook",
                                                         "secret": "s" * 20, "region": "us"}).json()
        assert ep["region"] == "us" and ep["residency_ok"] is False
        ctx = w.app.state.ctx
        with owner_scope(w.oid):
            assert integration.deliver_now(ctx, ep["id"], post=lambda *a: (200, ""))["refused"] == 1
        sig = signature(pa, "int_endpoint", ep["id"], "cross_region", "approved", totp_code=pa.code())
        r = pa.client.post(f"{V1}/integration/endpoints/{ep['id']}/cross-region", json={"signature": sig})
        assert r.status_code == 200, r.text
        assert r.json()["residency_ok"] is True and r.json()["cross_region_signature_id"]
        with owner_scope(w.oid):
            assert "refused" not in integration.deliver_now(ctx, ep["id"], post=lambda *a: (200, ""))
    finally:
        w.close()
