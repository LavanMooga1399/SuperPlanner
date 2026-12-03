"""Sample `meddev_m10` (M10-DESIGN 13.1), lean: `meddev_m9` plus, in QC, UDI device records (GS1 prefix 952 is
reserved for examples), bilingual label templates `SYR-EACH` / `SYR-CASE`, two printers, the `PHARMACO` agreement,
`dhr_required`, one validation package (OQ of the sample environment), one HA drill evidence record, then Part 11 mode.

Sample shortcuts (fictional data, no signatures): templates and the agreement are set `approved` directly and Part 11
mode is switched on without the signed flow; the lot scenarios of 13.1 (released / in review / awaiting sterility)
are left to the live demo.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ...db.ownership import owner_scope
from ..db_models import MfgItemRow, MfgPlantRow
from ..db_models_m8 import MfgItemPackagingRow
from ..db_models_m10 import LblTemplateRow, QaCustomerAgreementRow, ValPackageRow

#: the design's SYR-3ML-LL / PFS-1ML are MDV-SYR-03 / MDV-SYR-10 in the meddev_m8/m9 item master
DEVICES = {("MDV-SYR-03", "each"): "09521234500018", ("MDV-SYR-03", "case"): "19521234500015",
           ("MDV-SYR-10", "each"): "09521234500025"}


def _elements(level: str) -> list[dict[str, Any]]:
    return [{"kind": "field", "x_mm": 2, "y_mm": 2, "font_pt": 8, "bold": True, "field": "item.name"},
            {"kind": "text", "x_mm": 2, "y_mm": 6, "font_pt": 6, "lang": "en", "text": "Sterile EO - single use"},
            {"kind": "text", "x_mm": 2, "y_mm": 9, "font_pt": 6, "lang": "fr", "text": "Sterile OE - usage unique"},
            {"kind": "barcode", "x_mm": 2, "y_mm": 13, "barcode": {"symbology": "gs1_datamatrix", "module_mm": 0.5,
                                                                   "ais": ["01", "17", "10"]}},
            {"kind": "barcode", "x_mm": 2, "y_mm": 30 if level == "case" else 28, "h_mm": 8,
             "barcode": {"symbology": "gs1_128", "module_mm": 0.25, "ais": ["01", "17", "10"]}}]


def load_org_sample_m10(ctx: Any, admin_id: str, org_slug: str) -> dict[str, Any]:
    from ....qa.model_m10 import AgreementInput
    from ....udi.model import LabelTemplateInput, PrinterInput, UdiDeviceInput
    from ....validation.model import EvidenceInput
    from ...db.models import new_id, utcnow
    from . import coa, labels, udi, valpkg
    from .samples_m9 import _Act, load_org_sample

    out = load_org_sample(ctx, admin_id, org_slug)
    qc = out["nodes"]["QC"]
    a = _Act(admin_id)
    db = ctx.db
    with owner_scope(qc):
        with db.write() as s:
            p = s.execute(select(MfgPlantRow)).scalars().one()
            p.qa_settings = {**(p.qa_settings or {}), "dhr_required": True}
            p.attributes = {**(p.attributes or {}), "languages": ["en", "fr"]}
            pk = {}
            for (pn, level) in DEVICES:
                it = s.execute(select(MfgItemRow).where(MfgItemRow.part_number == pn)).scalars().first()
                if it is None:
                    continue
                if pn == "MDV-SYR-03":
                    out["_syr"] = it.id
                row = s.execute(select(MfgItemPackagingRow).where(MfgItemPackagingRow.item_id == it.id,
                                                                  MfgItemPackagingRow.level == level)).scalars().first()
                if row is not None:
                    pk[(pn, level)] = (row.id, int(row.qty_base))
        devices = 0
        for key, (pid, qty) in pk.items():
            udi.put_device(ctx, a, UdiDeviceInput.model_validate({
                "packaging_id": pid, "gtin": DEVICES[key], "qty_per_package": max(1, qty),
                "attrs": {"brand": "Example Medical", "version_model": key[0], "description": "Luer-lock syringe",
                          "gmdn_code": "47017", "gmdn_term": "General-purpose syringe", "fda_class": "II",
                          "hc_class": "II"}}), None)
            devices += 1
        tpl = []
        for code, level in (("SYR-EACH", "each"), ("SYR-CASE", "case")):
            tpl.append(labels.create_template(ctx, a, LabelTemplateInput.model_validate({
                "code": code, "name": f"Syringe {level}", "level": level, "width_mm": 60, "height_mm": 45,
                "dpi": 300, "languages": ["en", "fr"], "elements": _elements(level)}))["id"])
        for code, kind in (("ZPL-QC1", "zpl_raw"), ("DL-QC", "download")):
            labels.create_printer(ctx, a, PrinterInput(code=code, name=f"Printer {code}", kind=kind,
                                                       host="printer-qc1.invalid" if kind == "zpl_raw" else ""))
        ag = coa.create_agreement(ctx, a, AgreementInput.model_validate({
            "customer": "PHARMACO", "title": "Syringes CoA and batch pack",
            "item_ids": [out["_syr"]] if out.get("_syr") else [],
            "coa": {"language": "en_fr", "statement": "The lot conforms to the agreed specification.",
                    "statement_fr": "Le lot est conforme a la specification convenue.",
                    "characteristics": [
                        {"code": "BREAK", "label": "Plunger break-loose force", "label_fr": "Force de decollement"},
                        {"code": "GLIDE", "label": "Glide force", "label_fr": "Force de glissement",
                         "spec": {"lsl": 2.0, "usl": 5.0, "unit": "N"}},
                        {"code": "PART", "label": "Particulate", "label_fr": "Particules", "report": "summary"},
                        {"code": "STER", "label": "Sterility", "label_fr": "Sterilite", "report": "pass"}]},
            "pack": {"documents": ["coa", "coc", "ster_cert", "dhr_summary"]}}))
        with db.write() as s:
            now = utcnow()
            for r in s.execute(select(LblTemplateRow).where(LblTemplateRow.id.in_(tpl))).scalars():
                r.status, r.approved_at, r.row_version = "approved", now, r.row_version + 1
            g = s.get(QaCustomerAgreementRow, ag["id"])
            g.status, g.row_version = "approved", g.row_version + 1
        valpkg.upload_evidence(ctx, a, EvidenceInput(kind="ha_drill", title="Compose failover drill (sample)",
                                                     provisional=True, content={
                                                         "rto_s": 24.8, "rto_target_s": 60, "acknowledged": 612,
                                                         "missing": [], "duplicates": [], "ok": True}))
        with db.write() as s:
            now = utcnow()
            from .m10common import number

            r = ValPackageRow(id=new_id("vpk_"), number=number(s, "VP", ValPackageRow), kind="oq",
                              params={"label": "OQ sample environment"}, status="running", baseline_id=None,
                              prev_baseline_id=None, manifest=None, sha256=None, file_path=None, data=None,
                              size=None, error=None, row_version=1, created_at=now, updated_at=now)
            s.add(r)
            s.flush()
            valpkg.build_in(ctx, s, r, None, admin_id)
            pkg = r.number
        with db.write() as s:
            p = s.execute(select(MfgPlantRow)).scalars().one()
            p.part11_mode, p.assistant_enabled = True, False
    out.pop("_syr", None)
    out["m10"] = {"devices": devices, "templates": len(tpl), "printers": 2, "agreement": ag["number"],
                  "package": pkg, "part11": True}
    return out
