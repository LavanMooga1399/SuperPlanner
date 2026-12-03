"""M10 7 (UDI-01..05, UDI-07, LBL-02/05 pure parts): GS1 element strings, parser, Code 128, DataMatrix against a
reference encoder's matrices, ZPL, reconciliation totals and GUDID rules."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from superplanner.api.errors import ApiError
from superplanner.udi import barcode as B
from superplanner.udi import gs1, gudid_rules, recon, zpl
from superplanner.udi import labels as L

GS = "\x1d"
UDI02 = "0109521234500018" "17281130" "10A2611QC07" + GS + "21SN0001"


@pytest.mark.req("M10-UDI-01")
def test_gtin_check_digit():
    assert gs1.check_digit("0952123450001") == 8
    assert gs1.normalise("09521234500018") == "09521234500018"
    assert gs1.normalise("9521234500018") == "09521234500018"           # GTIN-13 -> 14
    with pytest.raises(ApiError) as e:
        gs1.normalise("09521234500019")
    assert e.value.status == 422 and e.value.code == "UDI_GTIN_CHECK" and e.value.details["expected_check_digit"] == 8


@pytest.mark.req("M10-UDI-02")
def test_element_string_and_hri():
    v = gs1.values(gtin="09521234500018", lot="A2611QC07", serial="SN0001", expiry=date(2028, 11, 30))
    assert gs1.element_string(v) == UDI02
    assert gs1.hri(v) == "(01)09521234500018(17)281130(10)A2611QC07(21)SN0001"
    with pytest.raises(ApiError) as e:
        gs1.values(gtin="09521234500018", lot="A 1")                          # space is not in set 82
    assert e.value.code == "UDI_CHARSET"
    with pytest.raises(ApiError) as e:
        gs1.values(gtin="09521234500018", lot="A1", expiry_required=True)
    assert e.value.code == "UDI_EXPIRY_MISSING"


@pytest.mark.req("M10-UDI-03")
def test_parse_prefix_gs_and_hri_forms():
    want = {"01": "09521234500018", "17": "281130", "10": "A2611QC07", "21": "SN0001"}
    a = gs1.parse("]d2" + UDI02)
    b = gs1.parse(UDI02.replace(GS, "<GS>"))
    c = gs1.parse("(01)09521234500018(17)281130(10)A2611QC07(21)SN0001")
    assert a["ais"] == b["ais"] == c["ais"] == want
    assert a["symbology"] == "]d2" and a["ok"] and a["expiry"] == date(2028, 11, 30) and a["gtin_check_ok"]
    bad = gs1.parse("0109521234500019")
    assert not bad["ok"] and bad["gtin_check_ok"] is False


@pytest.mark.req("M10-UDI-04")
def test_datamatrix_matches_reference_matrices():
    fx = json.loads((Path(__file__).parent / "fixtures" / "datamatrix_ref.json").read_text())
    assert len({f["data"] for f in fx}) == 3
    for f in fx:
        ref = [list(map(int, r)) for r in f["rows"]]
        if f["corner_fill"]:        # ISO 16022 fixed corner pattern (the reference leaves it light)
            n = f["size"]
            ref[n - 2][n - 2] = ref[n - 3][n - 3] = 1
        assert B.datamatrix(f["data"], size=f["size"]) == ref, f["size"]
    # GS1: FNC1 first, digit pairs, GS -> FNC1
    assert B.dm_codewords("0109" + GS + "21A") == [232, 131, 139, 232, 151, 66]
    assert len(B.datamatrix(UDI02)) == 22


@pytest.mark.req("M10-UDI-05")
def test_gs1_128_codewords_hand_calculation():
    vals = B.code128_values(UDI02)
    body = [105, 102, 1, 9, 52, 12, 34, 50, 0, 18, 17, 28, 11, 30, 10,      # Start C, FNC1, 26 digits as pairs
            100, 33, 18, 22, 17, 17, 49, 35, 16, 23,                       # Code B "A2611QC07"
            102, 18, 17, 51, 46,                                           # FNC1, "21SN"
            99, 0, 1]                                                      # Code C "0001"
    check = (body[0] + sum(i * v for i, v in enumerate(body[1:], start=1))) % 103
    assert vals == body + [check, 106] and check == 100
    mods = B.code128_modules(UDI02)
    assert len(mods) == 11 * (len(body) + 1) + 13 and mods[:4] == [1, 1, 0, 1]


TEMPLATE = {"code": "SYR-EACH", "name": "Each", "level": "each", "width_mm": 60, "height_mm": 40, "dpi": 300,
            "languages": ["en", "fr"], "elements": [
                {"kind": "field", "x_mm": 2, "y_mm": 2, "rotation": 0, "font_pt": 8, "field": "item.name"},
                {"kind": "field", "x_mm": 2, "y_mm": 6, "rotation": 0, "font_pt": 6, "field": "symbols.single_use",
                 "lang": "fr"},
                {"kind": "barcode", "x_mm": 2, "y_mm": 10, "rotation": 0,
                 "barcode": {"symbology": "gs1_datamatrix", "module_mm": 0.5, "ais": ["01", "17", "10", "21"]}},
                {"kind": "barcode", "x_mm": 2, "y_mm": 24, "h_mm": 8, "rotation": 0,
                 "barcode": {"symbology": "gs1_128", "module_mm": 0.2, "ais": ["01", "17", "10", "21"],
                             "hri": True}},
                {"kind": "box", "x_mm": 0.5, "y_mm": 0.5, "w_mm": 59, "h_mm": 39, "rotation": 0}]}
DATA = {"item.name": "Syringe 3 mL ^ Luer", "udi.gtin": "09521234500018", "lot.number": "A2611QC07",
        "lot.expiry": "2028-11-30", "serial": "SN0001"}


@pytest.mark.req("M10-LBL-05")
def test_zpl_output():
    z = zpl.label(TEMPLATE, DATA, 300, copies=5)
    assert "^BXN,6,200,,,,_^FD_1" + UDI02.replace(GS, "_1") + "^FS" in z
    bc = z.split("^BCN,94,Y,N,N^FD", 1)[1].split("^FS", 1)[0]
    assert bc.startswith(">;>8") and zpl.strip_bc(bc) == UDI02
    assert "^FH\\^FDSyringe 3 mL \\5E Luer^FS" in z and "Ne pas r\\C3\\A9utiliser" in z and "^PQ5,0,1,Y" in z


def test_svg_and_pdf_label():
    svg = L.svg(TEMPLATE, DATA)
    assert svg.startswith("<svg") and "SPECIMEN" in svg and svg.count("<rect") > 50
    pdf, warns = L.pdf(TEMPLATE, [DATA, {**DATA, "serial": "SN0002"}], title="t",
                       created_at=datetime(2026, 1, 1, tzinfo=UTC), content_sha256="0" * 64)
    assert pdf.startswith(b"%PDF") and b"/Count 2" in pdf and warns == []
    small = {**TEMPLATE["elements"][3], "barcode": {**TEMPLATE["elements"][3]["barcode"], "module_mm": 0.1}}
    with pytest.raises(ApiError) as e:
        L.validate({**TEMPLATE, "dpi": 203, "elements": [small]})          # 0.1 mm < one 203 dpi dot
    assert e.value.code == "LBL_MODULE_TOO_SMALL"


@pytest.mark.req("M10-LBL-02")
def test_recon_totals():
    ev = [{"kind": "printed", "qty": 1000}, {"kind": "reprint", "qty": 2}, {"kind": "used", "qty": 990},
          {"kind": "destroyed", "qty": 9}, {"kind": "retained", "qty": 2}]
    assert recon.totals(1000, ev)["diff"] == 1
    assert recon.totals(1000, ev + [{"kind": "destroyed", "qty": 1}])["diff"] == 0
    p = gs1.parse("]d2" + UDI02.replace("A2611QC07", "A2611QC08"))
    assert set(recon.compare(p, DATA, ["SN0001"])) == {"lot"}


@pytest.mark.req("M10-UDI-07")
def test_gudid_rules_three_errors():
    row = {"gtin": "09521234500018", "di_kind": "base", "qty_per_package": 1, "contains_gtin": None,
           "pi_flags": {"lot": True, "expiry": True}, "attrs": {"brand": "", "version_model": "SYR-3",
                                                                "gmdn_code": "1234", "fda_product_codes": ["FMF"],
                                                                "mri_safety": "mr_safe"},
           "templates": [{"code": "SYR-EACH", "version": 1, "ais": {"01", "10"}}]}
    errors, _w = gudid_rules.gudid_check([row])
    assert sorted(e["element"] for e in errors) == ["Brand Name", "Expiration Date", "GMDN Code"]
    from superplanner.api.mfg.services.udi import build_export

    data, result = build_export("gudid", "csv", [row])
    assert result["rows"] == 1 and len(result["errors"]) == 3
    assert data.decode().startswith("# rule_version=gudid-2026.1\nPrimary DI Number,")
