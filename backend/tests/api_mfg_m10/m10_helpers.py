"""M10 test worlds: an accounts-mode plant (M7 World) with a lot-controlled syringe made in two operations from a
lot-controlled barrel; floor events backdated so operation times / waits are known."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api_mfg_m7"))

from m7_helpers import World, preview, signature  # noqa: E402,F401

T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=20)


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


_N = [0]


def cid() -> str:
    _N[0] += 1
    return f"m10-{_N[0]:06d}"


def plant(api: Any, *, max_minutes: int | None = 120, max_wait: int | None = 240, dhr: bool = True,
          serialized: bool = False) -> dict[str, Any]:
    st = api.location("ST")
    g = api.post("/groups", {"code": "FLA", "name": "Final assembly"})
    line = api.post("/lines", {"group_id": g["id"], "code": "FLA-01", "name": "Line A"})
    brl = api.item("BRL-3ML", lot_controlled=True)
    syr = api.item("SYR-3ML-LL", "make", lot_controlled=True, lead_time_days=1, shelf_life_days=1095,
                   serialized=serialized)
    b = api.post("/boms", {"item_id": syr["id"], "lines": [{"find_number": "1", "child_item_id": brl["id"],
                                                            "qty_per": 1, "operation_seq": 10}]})
    api.post(f"/boms/{b['id']}/release", {}, status=200, version=b["row_version"])
    rt = api.post("/routings", {"item_id": syr["id"], "operations": [
        {"seq": 10, "name": "Assembly", "group_id": g["id"], "run_minutes": 0.01, "max_minutes": max_minutes,
         "max_wait_minutes": max_wait},
        {"seq": 20, "name": "Pack", "group_id": g["id"], "run_minutes": 0.01}]})
    api.post(f"/routings/{rt['id']}/release", {}, status=200, version=rt["row_version"])
    api.receive(brl["id"], st["id"], 50_000, lot_code="BRL-01")
    if dhr:
        api.put(f"/items/{syr['id']}/planning", {"dhr_required": True}, 0)
    return {"st": st, "line": line, "brl": brl, "syr": syr, "group": g}


def make_lot(api: Any, p: dict[str, Any], *, qty: int = 100, good: int | None = None,
             op10_minutes: float = 100, wait: float = 60, op20_minutes: float = 30, late_hours: float = 0,
             ) -> dict[str, Any]:
    """A WO through op 10 / op 20 with times relative to T0 (minutes), issued from BRL-01; the completion of op 20
    receives into the lot named after the WO."""
    good = qty if good is None else good
    wo = api.post("/work-orders", {"item_id": p["syr"]["id"], "qty": qty, "due_date": (date.today() + timedelta(
        days=5)).isoformat(), "start_date": (date.today() - timedelta(days=1)).isoformat(),
                                   "receipt_location_id": p["st"]["id"]})
    wo = api.post(f"/work-orders/{wo['id']}/release", {}, status=200, version=wo["row_version"])
    ops = api.get(f"/work-orders/{wo['id']}/operations")["items"]
    o10, o20 = ops[0]["id"], ops[1]["id"]
    comp = api.get(f"/work-orders/{wo['id']}")["components"][0]
    api.post("/inventory/postings", {"type": "wo_issue", "lines": [
        {"wo_component_id": comp["id"], "location_id": p["st"]["id"], "qty": qty, "lot_code": "BRL-01"}]})
    line = p["line"]["id"]

    def ev(op: str, kind: str, minute: float, **kw: Any) -> dict[str, Any]:
        return api.post("/floor/events", {"client_event_id": cid(), "wo_operation_id": op, "event_type": kind,
                                          "event_at": at(minute), "line_id": line, **kw}, status=201)
    ev(o10, "start", 0)
    ev(o10, "complete", op10_minutes, qty_good=good, qty_scrap=qty - good)
    s20 = op10_minutes + wait
    ev(o20, "start", s20)
    end = s20 + op20_minutes
    if late_hours:
        ev(o20, "report", end - late_hours * 60 + 1, qty_good=0)
    ev(o20, "complete", end, qty_good=good)
    # the last operation's completion receives the good quantity into lot <WO number> (M4 floor receipt)
    lot = next(x for x in api.get("/lots", item_id=p["syr"]["id"])["items"] if x["lot_code"] == wo["number"])
    return {"wo": wo, "o10": o10, "o20": o20, "lot": lot}


__all__ = ["World", "at", "cid", "make_lot", "plant", "preview", "signature"]
