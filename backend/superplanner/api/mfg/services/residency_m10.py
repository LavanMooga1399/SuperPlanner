"""M10-DESIGN 9.1 signed residency decisions: `plant.assistant_on` (the assistant of a Part 11 plant or of a plant
whose AI endpoint is outside the data region) and `int_endpoint.cross_region` (an outbound endpoint in another
region)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ....esig import content as C
from ...context import AppContext
from ...errors import ApiError
from .. import repo
from .common import read_tx, write_tx


def _ep_loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    from ..db_models_m5 import IntEndpointRow

    r = repo.get_row(s, IntEndpointRow, record_id, what="Endpoint", lock=lock)
    content = {"id": r.id, "name": r.name, "url": r.url, "region": r.region,
               "statement": "Allow outbound delivery to an endpoint outside the organisation's data region."}
    return C.Loaded(r, content, r.row_version, None, [("Endpoint", r.name), ("Region", r.region or "-")])


C.register("int_endpoint", _ep_loader)


def blocked(ctx: AppContext, s: Session) -> bool:
    from ....orgs.residency import assistant_blocked, org_region
    from ..db_models import MfgPlantRow

    part11 = bool(s.execute(select(MfgPlantRow.part11_mode)).scalar() or False)
    return assistant_blocked(ctx.settings, part11, org_region(ctx, s))


def assistant_on(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    auth = esig.authenticate(ctx, a, "plant", "assistant_on", body.signature)
    with write_tx(ctx) as (s, plant):
        out = esig.sign(s, a, auth, "plant", plant.id, "assistant_on", body.signature)
        if out.pending is not None:
            return out.pending
        plant.assistant_enabled = True
        plant.row_version += 1
        s.flush()
        audit_regulated(s, "plant", plant.id, "assistant_on", before={"assistant_enabled": False},
                        after={"assistant_enabled": True},
                        reason=(body.signature.comment if body.signature and body.signature.comment else "assistant on"),
                        record_version=plant.row_version,
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        return {"assistant_enabled": True, "assistant_allow_whatif": bool(plant.assistant_allow_whatif),
                "signature_id": out.signature_ids[-1] if out.signature_ids else None}


def guard_assistant_settings(ctx: AppContext, turning_on: bool) -> None:
    """PUT /plant/assistant cannot switch the assistant on where residency needs the signed switch."""
    if not turning_on:
        return
    with read_tx(ctx) as s:
        from ..db_models import MfgPlantRow

        cur = bool(s.execute(select(MfgPlantRow.assistant_enabled)).scalar())
        if not cur and blocked(ctx, s):
            raise ApiError(409, "RESIDENCY_ASSISTANT", "The assistant of this plant is switched on by a signed "
                           "decision (POST /mfg/plant/assistant-on).", {})


def endpoint_cross_region(ctx: AppContext, a: Any, endpoint_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from ..db_models_m5 import IntEndpointRow
    from . import esig
    from .integration import endpoint_record

    auth = esig.authenticate(ctx, a, "int_endpoint", "cross_region", body.signature)
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, IntEndpointRow, endpoint_id, what="Endpoint", lock=True)
        out = esig.sign(s, a, auth, "int_endpoint", r.id, "cross_region", body.signature)
        if out.pending is not None:
            return out.pending
        r.cross_region_signature_id = out.signature_ids[-1] if out.signature_ids else None
        r.row_version += 1
        s.flush()
        audit_regulated(s, "plant", r.id, "endpoint_cross_region", after={"region": r.region},
                        reason=(body.signature.comment if body.signature and body.signature.comment else
                                "cross-region endpoint"), record_version=r.row_version,
                        signature_id=r.cross_region_signature_id)
        return endpoint_record(s, r)
