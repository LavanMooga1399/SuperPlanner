"""Document layouts (M10 5): `dhr`, `coa`, `coc`, `ster_cert`, `validation`.

Layouts turn record dictionaries into `render.doc` blocks; they never read the database. Bilingual output (en and
fr side by side) when `langs` contains both.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

from . import doc as D

FR: dict[str, str] = {
    "Summary": "Sommaire", "Record": "Dossier", "Number": "Numéro", "Version": "Version", "Status": "Statut",
    "Decision": "Décision", "Item": "Article", "Revision": "Révision", "Lot": "Lot", "Work orders": "Ordres de travail",
    "Assembled": "Assemblé", "Released": "Libéré", "Content sha256": "Empreinte sha256 du contenu",
    "Exceptions": "Exceptions", "Signatures": "Signatures", "Section hashes": "Empreintes des sections",
    "Code": "Code", "Severity": "Gravité", "Disposition": "Disposition", "Reference": "Référence",
    "Comment": "Commentaire", "Section": "Section", "No signatures": "Aucune signature",
    "header": "En-tête", "materials": "Matières", "operations": "Opérations", "equipment": "Équipement",
    "inspections": "Inspections", "nonconformance": "Non-conformités", "sterilisation": "Stérilisation",
    "labels": "Étiquettes", "serials": "Numéros de série", "genealogy": "Généalogie", "holds": "Blocages",
    "review": "Revue", "Characteristic": "Caractéristique", "Specification": "Spécification", "Result": "Résultat",
    "Conforms": "Conforme", "Customer": "Client", "Quantity": "Quantité", "Expiry": "Expiration",
    "Certificate of analysis": "Certificat d'analyse", "Certificate of conformance": "Certificat de conformité",
    "Sterilisation certificate": "Certificat de stérilisation", "Device history record": "Historique du dispositif",
    "Statement": "Déclaration", "Load": "Charge", "Chamber": "Chambre", "Cycle": "Cycle",
    "Release mode": "Mode de libération", "Serial ranges": "Plages de numéros de série", "From": "De", "To": "À",
    "yes": "oui", "no": "non", "Validation document": "Document de validation", "n": "n",
}
SECTION_TITLES = {"header": "Header", "materials": "Materials", "operations": "Operations", "equipment": "Equipment",
                  "inspections": "Inspections", "nonconformance": "Nonconformance and deviations",
                  "sterilisation": "Sterilisation", "labels": "Labels", "serials": "Serials", "genealogy": "Genealogy",
                  "holds": "Holds", "review": "Review"}
MAX_COLS = 8
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


class Lbl:
    def __init__(self, langs: Iterable[str] | None) -> None:
        ls = {(x or "")[:2] for x in (langs or ["en"])}
        self.bi = "en" in ls and "fr" in ls

    def __call__(self, en: str) -> str:
        return f"{en} / {FR[en]}" if self.bi and en in FR and FR[en] != en else en


def fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:.6g}"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, dict):
        if {"part_number", "name"} <= set(v):
            return f"{v['part_number']} {v['name']}".strip()
        if "number" in v and len(v) <= 4:
            return str(v["number"])
        return "; ".join(f"{k}: {fmt(x)}" for k, x in v.items() if not isinstance(x, (dict, list)))
    if isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v):
            return ", ".join(fmt(x) for x in v)
        return f"{len(v)} rows"
    s = str(v)
    if ISO.match(s):                                             # ISO timestamps: drop microseconds
        s = s.split(".")[0].replace("T", " ") + ("Z" if s.endswith("Z") else "")
    return s


def _humanize(k: str) -> str:
    return k.replace("_", " ").capitalize()


def generic(data: dict[str, Any], lbl: Lbl) -> list[D.Block]:
    """Scalar keys as a key-value grid; lists of objects as tables (first MAX_COLS scalar columns)."""
    blocks: list[D.Block] = []
    kv: list[tuple[str, str]] = []
    tables: list[tuple[str, list[dict[str, Any]]]] = []
    for k in sorted(data):
        v = data[k]
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            tables.append((k, v))
        elif isinstance(v, dict) and v and not ({"part_number", "name"} <= set(v)) and \
                any(isinstance(x, (dict, list)) for x in v.values()):
            tables.append((k, [v]))
        else:
            kv.append((lbl(_humanize(k)), fmt(v)))
    if kv:
        blocks.append(D.KeyValues(kv))
    for k, rows in tables:
        cols: list[str] = []
        for r in rows:
            for c in r:
                if c not in cols and c not in ("id", "lot_id", "posting_id", "item_id", "fingerprint"):
                    cols.append(c)
        cols = cols[:MAX_COLS]
        blocks.append(D.Para(lbl(_humanize(k)), size=9, bold=True))
        blocks.append(D.Table(columns=[_humanize(c) for c in cols], rows=[[fmt(r.get(c)) for c in cols] for r in rows]))
    if not blocks:
        blocks.append(D.Para("-"))
    return blocks


def manifestation(sig: dict[str, Any], lang: str = "en") -> str:
    """"Released by Marie Tremblay (mtremblay) on 2026-11-23 14:05:12 EST (UTC-05:00) - meaning: released"."""
    from ..esig.model import MEANING_LABELS

    verb = MEANING_LABELS.get(lang, MEANING_LABELS["en"]).get(sig.get("meaning") or "", str(sig.get("meaning")))
    when = sig.get("signed_at_local") or fmt(sig.get("signed_at"))
    text = (f"{verb} by {sig.get('signer_legal_name')} ({sig.get('signer_username')}) on {when} - "
            f"meaning: {sig.get('meaning')}")
    if sig.get("comment"):
        text += f" - {sig['comment']}"
    if sig.get("status") == "superseded":
        text += " [superseded]"
    return text


def _signatures(sigs: list[dict[str, Any]], lbl: Lbl) -> list[D.Block]:
    out: list[D.Block] = [D.Heading(lbl("Signatures"), 2)]
    if not sigs:
        return out + [D.Para(lbl("No signatures"))]
    return out + [D.Signature(manifestation(x)) for x in sigs]


def dhr(rec: dict[str, Any], *, langs: Iterable[str] | None = None) -> list[D.Block]:
    """Summary (header, exceptions, signatures, section hashes) then every section in full; serials as ranges."""
    lbl = Lbl(langs)
    c = rec.get("content") or {}
    item = rec.get("item") or (c.get("header") or {}).get("item") or {}
    rows = [(lbl("Number"), f"{rec.get('number')}"), (lbl("Version"), str(rec.get("version"))),
            (lbl("Status"), fmt(rec.get("status"))), (lbl("Decision"), fmt(rec.get("decision"))),
            (lbl("Item"), fmt(item) if item else "-"),
            (lbl("Lot"), fmt(rec.get("lot_code"))), (lbl("Work orders"), fmt(rec.get("wo_numbers") or [])),
            (lbl("Assembled"), fmt(rec.get("assembled_at"))), (lbl("Released"), fmt(rec.get("released_at"))),
            (lbl("Content sha256"), str(rec.get("content_sha256")))]
    out: list[D.Block] = [D.Heading(lbl("Summary")), D.KeyValues(rows), D.Heading(lbl("Exceptions"), 2)]
    xs = rec.get("exceptions") or []
    if xs:
        out.append(D.Table(columns=[lbl("Code"), lbl("Severity"), lbl("Disposition"), lbl("Reference"),
                                    lbl("Comment")],
                           rows=[[x.get("code"), x.get("severity"), fmt(x.get("disposition")),
                                  fmt(x.get("ref_number") or x.get("ref")), fmt(x.get("comment"))] for x in xs],
                           widths=[0.22, 0.1, 0.13, 0.15, 0.4]))
    else:
        out.append(D.Para("-"))
    out += _signatures(rec.get("signatures") or [], lbl)
    hashes = rec.get("section_hashes") or {}
    out += [D.Heading(lbl("Section hashes"), 2),
            D.Table(columns=[lbl("Section"), "sha256"], rows=[[k, hashes[k]] for k in hashes], widths=[0.25, 0.75],
                    size=7)]
    for name in SECTION_TITLES:
        data = c.get(name)
        if data is None:
            continue
        out += [D.PageBreak() if name == "header" else D.Spacer(2),
                D.Heading(SECTION_TITLES[name] + (f" / {FR[name]}" if lbl.bi else ""))]
        if name == "serials":
            out.append(D.KeyValues([("Count", fmt(data.get("count"))), ("List sha256", fmt(data.get("list_sha256")))]))
            rng = data.get("ranges") or []
            if rng:
                out.append(D.Table(columns=[lbl("From"), lbl("To")], rows=[[a, b] for a, b in rng]))
            continue
        if name == "operations":
            for op in data.get("operations") or []:
                head = {k: v for k, v in op.items() if not isinstance(v, list) or
                        all(not isinstance(x, dict) for x in v)}
                out.append(D.Heading(f"{op.get('seq')} {op.get('name') or ''}".strip(), 3))
                out += generic(head, lbl)
                if isinstance(op.get("events"), list):
                    out += generic({"events": op["events"]}, lbl)
            rest = {k: v for k, v in data.items() if k != "operations"}
            if rest:
                out += generic(rest, lbl)
            continue
        out += generic(data, lbl)
    return out


def coa(rec: dict[str, Any], *, langs: Iterable[str] | None = None) -> list[D.Block]:
    lbl = Lbl(langs)
    item = rec.get("item") or {}
    rows = [(lbl("Number"), fmt(rec.get("number"))), (lbl("Customer"), fmt(rec.get("customer"))),
            (lbl("Item"), fmt(item) if item else "-"), (lbl("Lot"), fmt(rec.get("lot_code"))),
            (lbl("Quantity"), fmt(rec.get("qty"))), (lbl("Expiry"), fmt(rec.get("expiry"))),
            (lbl("Device history record"), fmt(rec.get("dhr_number")))]
    lines = rec.get("lines") or []
    out: list[D.Block] = [D.KeyValues(rows), D.Heading(lbl("Result"), 2),
                          D.Table(columns=[lbl("Characteristic"), lbl("Specification"), lbl("n"), lbl("Result"),
                                           lbl("Conforms")],
                                  rows=[[f"{x.get('code')} {x.get('name') or ''}".strip(), fmt(x.get("spec_text")),
                                         fmt(x.get("n")), fmt(x.get("result_text")),
                                         lbl("yes") if x.get("conforms") else lbl("no")] for x in lines],
                                  widths=[0.3, 0.25, 0.08, 0.25, 0.12])]
    if rec.get("statement"):
        out += [D.Heading(lbl("Statement"), 2), D.Para(str(rec["statement"]))]
    return out + _signatures(rec.get("signatures") or [], lbl)


def coc(rec: dict[str, Any], *, langs: Iterable[str] | None = None) -> list[D.Block]:
    lbl = Lbl(langs)
    item = rec.get("item") or {}
    rows = [(lbl("Item"), fmt(item) if item else "-"), (lbl("Lot"), fmt(rec.get("lot_code"))),
            (lbl("Quantity"), fmt(rec.get("qty"))), (lbl("Expiry"), fmt(rec.get("expiry"))),
            (lbl("Device history record"), f"{rec.get('dhr_number')} v{rec.get('dhr_version')}"),
            (lbl("Content sha256"), fmt(rec.get("content_sha256")))]
    out: list[D.Block] = [D.KeyValues(rows), D.Heading(lbl("Statement"), 2),
                          D.Para(str(rec.get("statement") or
                                     "The lot above was manufactured, inspected and released according to its "
                                     "device history record."))]
    return out + _signatures(rec.get("signatures") or [], lbl)


def ster_cert(rec: dict[str, Any], *, langs: Iterable[str] | None = None) -> list[D.Block]:
    lbl = Lbl(langs)
    item = rec.get("item") or {}
    out: list[D.Block] = [D.KeyValues([(lbl("Item"), fmt(item) if item else "-"),
                                       (lbl("Lot"), fmt(rec.get("lot_code"))),
                                       (lbl("Device history record"), fmt(rec.get("dhr_number")))])]
    loads = rec.get("loads") or []
    out.append(D.Table(columns=[lbl("Load"), lbl("Chamber"), lbl("Cycle"), lbl("Release mode"), lbl("Status"),
                                lbl("Released")],
                       rows=[[fmt(x.get("number")), fmt(x.get("chamber")), fmt(x.get("cycle_code")),
                              fmt(x.get("release_mode")), fmt(x.get("status")), fmt(x.get("release_signature"))]
                             for x in loads]))
    return out


def validation(rec: dict[str, Any], *, langs: Iterable[str] | None = None) -> list[D.Block]:
    """Protocols / reports: `sections` = [{title, text?, rows?: [[k, v]], table?: {columns, rows}}]."""
    lbl = Lbl(langs)
    out: list[D.Block] = []
    for sec in rec.get("sections") or []:
        out.append(D.Heading(str(sec.get("title") or ""), 2))
        if sec.get("text"):
            for para in str(sec["text"]).split("\n\n"):
                out.append(D.Para(para))
        if sec.get("rows"):
            out.append(D.KeyValues([(str(k), fmt(v)) for k, v in sec["rows"]]))
        if sec.get("table"):
            t = sec["table"]
            out.append(D.Table(columns=list(t["columns"]), rows=[[fmt(v) for v in r] for r in t["rows"]]))
    return out + _signatures(rec.get("signatures") or [], lbl)


TITLES = {"dhr": "Device history record", "coa": "Certificate of analysis", "coc": "Certificate of conformance",
          "ster_cert": "Sterilisation certificate", "validation": "Validation document"}
LAYOUTS = {"dhr": dhr, "coa": coa, "coc": coc, "ster_cert": ster_cert, "validation": validation}


def build(kind: str, rec: dict[str, Any], *, plant: str, number: str, version: int | None, content_sha256: str,
          created_at: datetime, generated_at_local: str, langs: Iterable[str] | None = None,
          paper: str = "letter", title: str | None = None) -> D.Document:
    lbl = Lbl(langs)
    return D.Document(title=title or lbl(TITLES[kind]), plant=plant, number=number, version=version,
                      content_sha256=content_sha256, created_at=created_at, generated_at_local=generated_at_local,
                      blocks=LAYOUTS[kind](rec, langs=langs), paper="a4" if paper == "a4" else "letter")
