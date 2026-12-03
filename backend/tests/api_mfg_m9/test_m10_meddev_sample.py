"""Organisation sample `meddev_m10` (M10-DESIGN 13.1, lean): meddev_m9 + QC UDI devices, label templates,
printers, customer agreement, OQ validation package, HA drill evidence, Part 11 on."""

from __future__ import annotations

from fastapi.testclient import TestClient

from m9_helpers import V1, Api, app_for, sign_up


def test_meddev_m10_org_sample(db_url, monkeypatch):
    from superplanner.api.mfg.services import dhr
    from superplanner.api.mfg.services.samples_m10 import load_org_sample_m10

    monkeypatch.setattr(dhr, "schedule", lambda *a, **k: None)
    app = app_for(db_url)
    with TestClient(app):
        admin = sign_up(app, "demo@meddev.example")
        org = admin.post(f"{V1}/orgs", json={"name": "Demo Meddev", "slug": "demo-meddev"}).json()
        uid = admin.get(f"{V1}/auth/session").json()["user"]["id"]
        out = load_org_sample_m10(app.state.ctx, uid, "demo-meddev")
        m = out["m10"]
        assert m["devices"] >= 2 and m["templates"] == 2 and m["agreement"] and m["package"].startswith("VP-"), m
        plants = {p["code"]: p for p in admin.get(f"{V1}/orgs/{org['id']}/plants").json()["items"]}
        qc = Api(admin, plants["QC"]["plant_owner_id"])
        pk = qc.get("/validation/packages")["items"]
        assert {p["kind"] for p in pk} == {"oq", "evidence"} and all(p["status"] == "completed" for p in pk)
        assert {t["status"] for t in qc.get("/labels/templates")["items"]} == {"approved"}
        assert qc.get("/udi/devices")["items"]
        from sqlalchemy import select

        from superplanner.api.db.ownership import owner_scope
        from superplanner.api.mfg.db_models import MfgPlantRow

        with owner_scope(plants["QC"]["plant_owner_id"]), app.state.ctx.db.read() as s:
            p = s.execute(select(MfgPlantRow)).scalars().one()
            assert p.part11_mode is True and p.assistant_enabled is False and p.qa_settings["dhr_required"]
