"""GUDID / Health Canada device data rules (M10 7.5). Encoded rule set; `RULE_VERSION` is written into every file.

Input rows are plain dicts: {gtin, di_kind, qty_per_package, contains_gtin, pi_flags, attrs, status, level,
item_part_number, templates: [{code, version, ais: set of AIs on the label}]}.
"""
from __future__ import annotations

import re
from typing import Any

from .gs1 import gtin_ok

RULE_VERSION = "gudid-2026.1"
HC_RULE_VERSION = "hc-mdall-2026.1"
MRI = {"mr_safe": "MR Safe", "mr_conditional": "MR Conditional", "mr_unsafe": "MR Unsafe",
       "not_evaluated": "Labeling does not contain MRI Safety Information", "no_info": "Labeling does not contain MRI "
       "Safety Information"}
GUDID_COLUMNS = ("Primary DI Number", "Issuing Agency", "Device Count", "Brand Name", "Version or Model",
                 "Catalog Number", "Device Description", "Commercial Distribution Status",
                 "Commercial Distribution Date", "Lot or Batch Number", "Manufacturing Date", "Serial Number",
                 "Expiration Date", "Kit", "Combination Product", "Rx", "OTC", "MRI Safety Status",
                 "Device Packaged as Sterile", "Sterilization Method", "Contains Natural Rubber Latex", "GMDN Code",
                 "GMDN Term", "FDA Product Code", "FDA Premarket Submission Number", "Package DI Number",
                 "Quantity per Package", "Contains DI Package", "Package Status")
HC_COLUMNS = ("Licence Number", "Device Class", "Device Name", "Catalog or Model Number", "Device Identifier",
              "Issuing Agency", "Quantity")


def _yn(v: bool) -> str:
    return "Y" if v else "N"


def gudid_row(d: dict[str, Any]) -> dict[str, Any]:
    a, pi = d.get("attrs") or {}, d.get("pi_flags") or {}
    pkg = d.get("di_kind") == "package"
    return {"Primary DI Number": "" if pkg else d["gtin"], "Issuing Agency": "GS1",
            "Device Count": 1 if pkg else d.get("qty_per_package", 1), "Brand Name": a.get("brand", ""),
            "Version or Model": a.get("version_model", ""), "Catalog Number": a.get("catalog_no", ""),
            "Device Description": a.get("description", ""), "Commercial Distribution Status": "In Commercial "
            "Distribution", "Commercial Distribution Date": d.get("commercial_distribution_date") or "",
            "Lot or Batch Number": _yn(pi.get("lot", True)), "Manufacturing Date": _yn(pi.get("mfg_date", False)),
            "Serial Number": _yn(pi.get("serial", False)), "Expiration Date": _yn(pi.get("expiry", True)),
            "Kit": _yn(a.get("kit", False)), "Combination Product": _yn(a.get("combination", False)),
            "Rx": _yn(a.get("rx", True)), "OTC": _yn(not a.get("rx", True)),
            "MRI Safety Status": MRI.get(a.get("mri_safety", ""), ""),
            "Device Packaged as Sterile": _yn(a.get("sterile", False)),
            "Sterilization Method": a.get("ster_method", ""), "Contains Natural Rubber Latex": _yn(a.get("latex",
                                                                                                         False)),
            "GMDN Code": a.get("gmdn_code", ""), "GMDN Term": a.get("gmdn_term", ""),
            "FDA Product Code": ";".join(a.get("fda_product_codes") or []),
            "FDA Premarket Submission Number": ";".join(a.get("premarket_nos") or []),
            "Package DI Number": d["gtin"] if pkg else "", "Quantity per Package": d.get("qty_per_package") if pkg
            else "", "Contains DI Package": d.get("contains_gtin") or "", "Package Status": "In Commercial "
            "Distribution" if pkg else ""}


def gudid_check(rows: list[dict[str, Any]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    gtins = {r["gtin"] for r in rows}

    def e(r: dict[str, Any], element: str, msg: str, warn: bool = False) -> None:
        (warnings if warn else errors).append({"gtin": r["gtin"], "element": element, "message": msg})

    for r in rows:
        a, pi = r.get("attrs") or {}, r.get("pi_flags") or {}
        if not gtin_ok(r["gtin"]):
            e(r, "Primary DI Number", "GTIN check digit is invalid.")
        if not a.get("brand"):
            e(r, "Brand Name", "Brand Name is required.")
        elif len(a["brand"]) > 80:
            e(r, "Brand Name", "Brand Name exceeds 80 characters.")
        if not a.get("version_model"):
            e(r, "Version or Model", "Version or Model is required.")
        if not re.fullmatch(r"[0-9]{5}", a.get("gmdn_code") or ""):
            e(r, "GMDN Code", "GMDN Code must be 5 digits.")
        for pc in a.get("fda_product_codes") or []:
            if not re.fullmatch(r"[A-Z]{3}", pc):
                e(r, "FDA Product Code", f"FDA Product Code {pc!r} must be three capital letters.")
        if not a.get("fda_product_codes"):
            e(r, "FDA Product Code", "No FDA Product Code.", warn=True)
        if not a.get("mri_safety"):
            e(r, "MRI Safety Status", "MRI Safety Status is not set.", warn=True)
        if a.get("sterile") and not a.get("ster_method"):
            e(r, "Sterilization Method", "A sterile device needs a sterilization method.")
        if not any(pi.get(k) for k in ("lot", "serial", "expiry", "mfg_date")):
            e(r, "Lot or Batch Number", "At least one production identifier is required.")
        if r.get("di_kind") == "package":
            if not r.get("contains_gtin"):
                e(r, "Contains DI Package", "A package DI names the DI it contains.")
            elif r["contains_gtin"] not in gtins:
                e(r, "Contains DI Package", f"Contained DI {r['contains_gtin']} is not part of the export.")
        for t in r.get("templates") or []:
            for flag, ai, name in (("expiry", "17", "Expiration Date"), ("lot", "10", "Lot or Batch Number"),
                                   ("serial", "21", "Serial Number"), ("mfg_date", "11", "Manufacturing Date")):
                if pi.get(flag) and ai not in t["ais"]:
                    e(r, name, f"Label template {t['code']} v{t['version']} does not encode ({ai}) although the "
                               f"{name.lower()} flag is set.")
    return errors, warnings


def hc_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    out, errors = [], []
    for r in rows:
        a = r.get("attrs") or {}
        if not a.get("hc_licence_no"):
            errors.append({"gtin": r["gtin"], "element": "Licence Number", "message": "No Health Canada licence."})
            continue
        out.append({"Licence Number": a["hc_licence_no"], "Device Class": a.get("hc_class", ""),
                    "Device Name": a.get("brand") or r.get("item_name", ""),
                    "Catalog or Model Number": a.get("catalog_no") or a.get("version_model", ""),
                    "Device Identifier": r["gtin"], "Issuing Agency": "GS1",
                    "Quantity": r.get("qty_per_package", 1)})
    out.sort(key=lambda x: (x["Licence Number"], x["Device Identifier"]))
    return out, errors
