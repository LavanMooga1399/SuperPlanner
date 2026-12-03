"""Deviation scope matching (M10-DESIGN 4.4). Pure.

A deviation applies to a DHR subject when its scope names the subject's item, lot or WO; it is *in scope* when the
subject's receipts fall inside the date window and the quantity received under the deviation (counted from
receipts across every lot in scope) does not exceed `max_qty`.
"""

from __future__ import annotations

from datetime import date
from typing import Any


def scope_check(scope: dict[str, Any], item_id: str, lot_ids: list[str], wo_ids: list[str],
                receipt_dates: list[date], used_qty: float) -> tuple[bool, str | None]:
    """(in_scope, issue) - issue: `item`, `window`, `qty` or None."""
    items, lots, wos = scope.get("item_ids") or [], scope.get("lot_ids") or [], scope.get("wo_ids") or []
    if items and item_id not in items:
        return False, "item"
    if lots and not set(lot_ids) & set(lots):
        return False, "lot"
    if wos and not set(wo_ids) & set(wos):
        return False, "wo"
    vf = date.fromisoformat(scope["valid_from"]) if scope.get("valid_from") else None
    vt = date.fromisoformat(scope["valid_to"]) if scope.get("valid_to") else None
    for d in receipt_dates:
        if (vf is not None and d < vf) or (vt is not None and d > vt):
            return False, "window"
    mx = scope.get("max_qty")
    if mx is not None and used_qty > float(mx) + 1e-9:
        return False, "qty"
    return True, None


def risk_score(risk: dict[str, Any]) -> int:
    return int(risk.get("severity") or 1) * int(risk.get("occurrence") or 1)


__all__ = ["risk_score", "scope_check"]
