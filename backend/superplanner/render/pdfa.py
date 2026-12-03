"""PDF/A-2b pieces: a deterministic sRGB ICC v2 output profile and the XMP metadata packet (M10 5).

The ICC profile is generated here (no binary profile ships with the code): an ICC v2 display-class RGB profile
with the sRGB D50-adapted primaries, D50 white point and a 2.2 gamma tone curve per channel.
"""
from __future__ import annotations

import struct
from datetime import datetime, timezone
from functools import lru_cache
from xml.sax.saxutils import escape

OUTPUT_CONDITION = "sRGB IEC61966-2.1"


def _s15(v: float) -> bytes:
    return struct.pack(">i", round(v * 65536))


def _xyz(x: float, y: float, z: float) -> bytes:
    return b"XYZ \0\0\0\0" + _s15(x) + _s15(y) + _s15(z)


def _desc(text: str) -> bytes:
    a = text.encode("ascii") + b"\0"
    # textDescriptionType: ascii, unicode (empty), scriptcode (empty, 67 bytes)
    return b"desc\0\0\0\0" + struct.pack(">I", len(a)) + a + struct.pack(">II", 0, 0) + struct.pack(">HB", 0, 0) \
        + b"\0" * 67


def _text(text: str) -> bytes:
    return b"text\0\0\0\0" + text.encode("ascii") + b"\0"


def _curv(gamma: float) -> bytes:
    return b"curv\0\0\0\0" + struct.pack(">IH", 1, round(gamma * 256)) + b"\0\0"


@lru_cache(maxsize=1)
def srgb_icc() -> bytes:
    tags: list[tuple[bytes, bytes]] = [
        (b"desc", _desc(OUTPUT_CONDITION)),
        (b"cprt", _text("No copyright, use freely")),
        (b"wtpt", _xyz(0.9642, 1.0, 0.8249)),
        (b"rXYZ", _xyz(0.4361, 0.2225, 0.0139)),
        (b"gXYZ", _xyz(0.3851, 0.7169, 0.0971)),
        (b"bXYZ", _xyz(0.1431, 0.0606, 0.7141)),
        (b"rTRC", _curv(2.2)),
        (b"gTRC", _curv(2.2)),
        (b"bTRC", _curv(2.2)),
    ]
    table = struct.pack(">I", len(tags))
    data = b""
    offset = 128 + 4 + 12 * len(tags)
    for sig, body in tags:
        body = body + b"\0" * (-len(body) % 4)
        table += sig + struct.pack(">II", offset + len(data), len(body))
        data += body
    size = 128 + len(table) + len(data)
    header = struct.pack(">I", size) + b"\0\0\0\0" + bytes([2, 0x10, 0, 0]) + b"mntr" + b"RGB " + b"XYZ " \
        + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acsp" + b"\0\0\0\0" + struct.pack(">I", 0) + b"\0" * 8 \
        + b"\0" * 8 + struct.pack(">I", 0) + _s15(0.9642) + _s15(1.0) + _s15(0.8249) + b"\0" * 4 + b"\0" * 16 \
        + b"\0" * 28
    assert len(header) == 128, len(header)
    return header + table + data


def pdf_date(at: datetime) -> str:
    at = at.astimezone(timezone.utc)
    return at.strftime("D:%Y%m%d%H%M%S+00'00'")


def xmp_date(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def xmp(*, title: str, producer: str, created: datetime, doc_id: str) -> bytes:
    t, p = escape(title), escape(producer)
    d = xmp_date(created)
    body = f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">
<pdfaid:part>2</pdfaid:part>
<pdfaid:conformance>B</pdfaid:conformance>
</rdf:Description>
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:format>application/pdf</dc:format>
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{t}</rdf:li></rdf:Alt></dc:title>
</rdf:Description>
<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/">
<xmp:CreateDate>{d}</xmp:CreateDate>
<xmp:ModifyDate>{d}</xmp:ModifyDate>
<xmp:MetadataDate>{d}</xmp:MetadataDate>
<xmp:CreatorTool>{p}</xmp:CreatorTool>
</rdf:Description>
<rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
<pdf:Producer>{p}</pdf:Producer>
</rdf:Description>
<rdf:Description rdf:about="" xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/">
<xmpMM:DocumentID>uuid:{doc_id[:8]}-{doc_id[8:12]}-{doc_id[12:16]}-{doc_id[16:20]}-{doc_id[20:32]}</xmpMM:DocumentID>
</rdf:Description>
</rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""
    return body.encode("utf-8")
