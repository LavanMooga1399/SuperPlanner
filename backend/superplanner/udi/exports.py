"""GUDID / Health Canada export files (M10 7.5): CSV, XLSX (openpyxl) or JSON with the rule version."""
from __future__ import annotations

import csv
import io
import json
from typing import Any


def write(fmt: str, columns: tuple[str, ...], rows: list[dict[str, Any]], meta: dict[str, Any]) -> bytes:
    if fmt == "json":
        return json.dumps({**meta, "rows": rows}, sort_keys=True, default=str, indent=1).encode("utf-8")
    if fmt == "xlsx":
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "devices"
        ws.append(list(columns))
        for r in rows:
            ws.append(["" if r.get(c) is None else str(r.get(c)) for c in columns])
        m = wb.create_sheet("about")
        for k, v in sorted(meta.items()):
            m.append([k, json.dumps(v, default=str) if isinstance(v, (list, dict)) else str(v)])
        wb.properties.creator = "SuperPlanner"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    buf = io.StringIO()
    buf.write(f"# rule_version={meta.get('rule_version')}\n")
    w = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")
