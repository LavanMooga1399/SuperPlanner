"""M10 5 renderer (M10-RND-01/02): deterministic PDF/A-2b bytes, WinAnsi subset fonts, glyph fallback."""

from __future__ import annotations

import re
import shutil
import subprocess
import zlib
from datetime import UTC, datetime

import pytest

from superplanner.render import doc as D
from superplanner.render import layouts as LAY
from superplanner.render import pdf as PDF
from superplanner.render.pdfa import srgb_icc
from superplanner.render.ttf_subset import TrueType, font


def _doc(text="Lot A1", rows=60, **kw) -> D.Document:
    return D.Document(title="Device history record", plant="Plant Montréal", number="DHR-000001", version=1,
                      content_sha256="ab" * 32, created_at=datetime(2026, 11, 23, 19, 5, 12, tzinfo=UTC),
                      generated_at_local="2026-11-23 14:05:12 EST (UTC-05:00)", blocks=[
                          D.Heading("Summary"), D.Para(text), D.KeyValues([("Lot", "A1"), ("Item", "SYR (3 mL)")]),
                          D.Table(["Seq", "Name"], [[str(i), "Operation " + "text " * i] for i in range(rows)]),
                          D.Signature("Released by Marie Tremblay (mtremblay) on 2026-11-23 14:05:12 EST "
                                      "(UTC-05:00) - meaning: released"),
                          D.Modules([[1, 0, 1, 1, 0, 0, 1] * 8], height_mm=8, hri="(01)09521234500018")], **kw)


@pytest.mark.req("M10-RND-01")
def test_deterministic_and_pdfa_structure():
    a, w1 = PDF.render(_doc())
    b, _ = PDF.render(_doc())
    assert a == b and not w1
    assert a.startswith(b"%PDF-1.7\n%") and all(c > 127 for c in a[10:14])
    assert b"/Encrypt" not in a and b"/OutputIntents" in a and b"/GTS_PDFA1" in a
    assert b"<pdfaid:part>2</pdfaid:part>" in a and b"<pdfaid:conformance>B</pdfaid:conformance>" in a
    assert a.count(b"/FontFile2") == 2 and b"/WinAnsiEncoding" in a
    assert re.search(rb"/ID \[<ABABABAB[0-9A-F]{24}> <ABABABAB[0-9A-F]{24}>\]", a)
    assert b"/CreationDate (D:20261123190512+00'00')" in a and b"<xmp:CreateDate>2026-11-23T19:05:12+00:00" in a
    # xref offsets point at the objects
    start = int(a.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
    lines = a[start:].split(b"\n")
    n = int(lines[1].split()[1])
    for i in range(1, n):
        off = int(lines[2 + i][:10])
        assert a[off:].startswith(f"{i} 0 obj".encode())
    # stream lengths are exact
    for m in re.finditer(rb"/Length (\d+) >>\nstream\n", a):
        ln = int(m.group(1))
        assert a[m.end() + ln:m.end() + ln + 10] == b"\nendstream"
    assert PDF.text_of(a).count("Page ") == PDF.text_of(a).count(" of ")
    # a different record time changes the bytes (no wall-clock leaks the other way)
    c, _ = PDF.render(_doc(rows=61))
    assert c != a


@pytest.mark.req("M10-RND-02")
def test_accents_euro_oe_and_cjk_fallback():
    pdf, warns = PDF.render(_doc("Français élève, cœur, Œuvre, prix 5 € et 漢"))
    txt = PDF.text_of(pdf)
    assert "élève, cœur, Œuvre, prix 5 € et ?" in txt
    assert warns == [{"code": "RENDER_GLYPH_MISSING", "chars": "漢", "message": "1 character(s) printed as '?'"}]


def test_subset_font_is_valid_truetype():
    full = font("regular")
    sub = TrueType.parse("x", full.subset({0x41: "A", 0xE9: "é", 0x80: "€", 0x9C: "œ"}))
    assert 5 <= sub.num_glyphs <= 8                  # .notdef + 4 (+ components of the composite é)
    for ch in "Aé€œ":
        assert sub.gid(ch) and sub.advance(ch) == full.advance(ch)
    assert sub.gid("B") == 0


def test_icc_header():
    icc = srgb_icc()
    assert int.from_bytes(icc[:4], "big") == len(icc) and icc[12:24] == b"mntrRGB XYZ " and icc[36:40] == b"acsp"


def test_page_break_and_row_split_repeats_header():
    blocks = [D.Table(["Col"], [["word " * 2500]])]
    pdf, _ = PDF.render(D.Document(
        title="T", plant="P", number="N", content_sha256="cd" * 32, created_at=datetime(2026, 1, 1, tzinfo=UTC),
        generated_at_local="2026-01-01 00:00:00 UTC (UTC+00:00)", blocks=blocks))
    txt = PDF.text_of(pdf)
    assert "Page 2 of 2" in txt and txt.count("Col") == 2


def test_dhr_layout_bilingual_and_serial_ranges():
    rec = {"number": "DHR-000002", "version": 1, "status": "released", "content_sha256": "ef" * 32,
           "section_hashes": {"header": "00" * 32}, "exceptions": [], "signatures": [
               {"meaning": "released", "signer_legal_name": "Marie Tremblay", "signer_username": "mtremblay",
                "signed_at_local": "2026-11-23 14:05:12 EST (UTC-05:00)"}],
           "content": {"header": {"item": {"part_number": "SYR", "name": "Syringe"}},
                       "serials": {"count": 3, "ranges": [["S1", "S3"]], "list_sha256": "x"},
                       "operations": {"operations": [{"seq": 10, "name": "Mould", "events": [{"type": "start"}]}]}}}
    d = LAY.build("dhr", rec, plant="P", number="DHR-000002", version=1, content_sha256="ef" * 32,
                  created_at=datetime(2026, 11, 23, tzinfo=UTC), generated_at_local="g", langs=["en", "fr-CA"])
    txt = PDF.text_of(PDF.render(d)[0])
    assert "Summary / Sommaire" in txt and "Serials / Numéros de série" in txt and "S3" in txt
    assert ("Released by Marie Tremblay (mtremblay) on 2026-11-23 14:05:12 EST (UTC-05:00) - meaning: released"
            in txt)


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler not installed")
def test_poppler_parses_without_errors(tmp_path):
    p = tmp_path / "t.pdf"
    p.write_bytes(PDF.render(_doc("Français € œ"))[0])
    r = subprocess.run(["pdftotext", str(p), "-"], capture_output=True, text=True, check=True)
    assert "Français € œ" in r.stdout and not r.stderr
    if shutil.which("pdffonts"):
        out = subprocess.run(["pdffonts", str(p)], capture_output=True, text=True, check=True).stdout
        assert out.count("yes yes") == 2


def test_flate_streams_decompress():
    pdf, _ = PDF.render(_doc())
    for m in re.finditer(rb"/Filter /FlateDecode[^>]*/Length (\d+) >>\nstream\n", pdf):
        zlib.decompress(pdf[m.end():m.end() + int(m.group(1))])
