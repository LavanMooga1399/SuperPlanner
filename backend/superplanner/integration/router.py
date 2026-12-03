"""`/api/v1/integration` (M5-DESIGN 4, 9): console (`integration_admin`) and machine endpoints (API token scopes
`integration.read` / `integration.write`). Workspace = the M2 `X-SP-Workspace` header (tokens: their own)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query
from fastapi.responses import JSONResponse, Response

from ..api.context import AppContext, get_ctx
from ..api.mfg.access import mfg_principal, require_integration
from ..api.mfg.router_m2 import Id, Limit, Offset, _if_match, _ok
from ..api.mfg.services import integration as svc
from ..api.mfg.services.qa_common import act as _act
from ..qa.model_m10 import SignInput as _SignIn
from .model import EndpointIn, MappingProfileIn, ReconciliationIn, SettingsIn, ValueMapsIn

router = APIRouter(prefix="/integration", tags=["integration"])
ADMIN = [require_integration("integration_admin")]
READ = [require_integration("integration.read")]
WRITE = [require_integration("integration.write")]


@router.get("/settings", dependencies=ADMIN)
def get_settings(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.get_settings(ctx))


@router.put("/settings", dependencies=ADMIN)
def put_settings(body: SettingsIn, if_match: str | None = _if_match(),
                 ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    rec = svc.put_settings(ctx, body, if_match)
    return _ok(rec, etag=rec["row_version"])


@router.get("/endpoints", dependencies=ADMIN)
def list_endpoints(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.list_endpoints(ctx))


@router.post("/endpoints", status_code=201, dependencies=ADMIN)
def create_endpoint(body: EndpointIn, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.create_endpoint(ctx, body), 201)


@router.put("/endpoints/{endpoint_id}", dependencies=ADMIN)
def update_endpoint(endpoint_id: str, body: EndpointIn, if_match: str | None = _if_match(),
                    ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.update_endpoint(ctx, endpoint_id, body, if_match))


@router.post("/endpoints/{endpoint_id}/cross-region", dependencies=ADMIN)
def endpoint_cross_region(endpoint_id: str, body: _SignIn, a: Any = Depends(_act),
                          ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    """M10-DESIGN 9.1: signed `int_endpoint.cross_region` exception for an endpoint outside the data region."""
    from ..api.mfg.services import residency_m10

    out = residency_m10.endpoint_cross_region(ctx, a, endpoint_id, body)
    return _ok(out, 202 if out.get("status") == "pending_signatures" else 200)


@router.delete("/endpoints/{endpoint_id}", status_code=204, dependencies=ADMIN)
def delete_endpoint(endpoint_id: str, if_match: str | None = _if_match(),
                    ctx: AppContext = Depends(get_ctx)) -> Response:
    svc.delete_endpoint(ctx, endpoint_id, if_match)
    return Response(status_code=204)


@router.post("/endpoints/{endpoint_id}/test", dependencies=ADMIN)
def test_endpoint(endpoint_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.deliver_now(ctx, endpoint_id))


@router.get("/value-maps", dependencies=ADMIN)
def get_value_maps(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.get_value_maps(ctx))


@router.put("/value-maps", dependencies=ADMIN)
def put_value_maps(body: ValueMapsIn, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.put_value_maps(ctx, body))


@router.post("/batches", dependencies=WRITE)
def post_batch(body: dict[str, Any] = Body(...), idem: str | None = Header(default=None, alias="Idempotency-Key",
                                                                           max_length=128),
               ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    rec, replayed, status = svc.post_batch(ctx, body, idem)
    return _ok(rec, status, headers={"Idempotent-Replay": "true"} if replayed else None)


@router.get("/batches", dependencies=READ)
def list_batches(limit: int = Limit(), offset: int = Offset(), ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.list_batches(ctx, limit, offset))


@router.get("/batches/{batch_id}", dependencies=READ)
def get_batch(batch_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.get_batch(ctx, batch_id))


@router.get("/events", dependencies=READ)
def pull_events(after: int = Query(default=0, ge=0), limit: int = Query(default=1000, ge=1, le=1000),
                types: str | None = Query(default=None, max_length=1000),
                ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.pull_events(ctx, after, limit, [t for t in (types or "").split(",") if t] or None))


@router.get("/deliveries", dependencies=ADMIN)
def list_deliveries(status: str | None = Query(default=None, pattern="^(pending|delivered|dead|parked|retry)$"),
                    endpoint_id: str | None = Id(), limit: int = Limit(), offset: int = Offset(),
                    ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.list_deliveries(ctx, status, endpoint_id, limit, offset))


@router.post("/deliveries/{delivery_id}/retry", dependencies=ADMIN)
def retry_delivery(delivery_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.retry_delivery(ctx, delivery_id))


@router.get("/mapping-profiles", dependencies=ADMIN)
def list_profiles(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.list_profiles(ctx))


@router.post("/mapping-profiles", status_code=201, dependencies=ADMIN)
def create_profile(body: MappingProfileIn, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.create_profile(ctx, body), 201)


@router.get("/filedrop/status", dependencies=ADMIN)
def filedrop_status(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.filedrop_status(ctx))


@router.post("/reconciliations", status_code=201, dependencies=ADMIN)
def create_reconciliation(body: ReconciliationIn, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.reconcile(ctx, body), 201)


@router.get("/reconciliations", dependencies=ADMIN)
def list_reconciliations(limit: int = Limit(), offset: int = Offset(),
                         ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.list_reconciliations(ctx, limit, offset))


@router.get("/reconciliations/{rec_id}", dependencies=ADMIN)
def get_reconciliation(rec_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.get_reconciliation(ctx, rec_id))


@router.get("/reconciliations/{rec_id}/export", dependencies=ADMIN)
def export_reconciliation(rec_id: str, format: str = Query(default="xlsx", pattern="^(xlsx|csv)$"),  # noqa: A002
                          ctx: AppContext = Depends(get_ctx)) -> Response:
    data, media, name = svc.export_reconciliation(ctx, rec_id, format)
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/reconciliations/{rec_id}/post-counts", dependencies=ADMIN)
def post_counts(rec_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    """4.8: the reviewed follow-up - one `count` posting setting the differing balances to the ERP quantities."""
    return _ok(svc.post_stock_counts(ctx, rec_id, reason="ERP_RECON"))


@router.post("/deliveries/{delivery_id}/park", dependencies=ADMIN)
def park_delivery(delivery_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    """Skip a blocking event for its endpoint (FIFO continues with the next one); `retry` un-parks it."""
    return _ok(svc.park_delivery(ctx, delivery_id))


@router.post("/deliveries/{delivery_id}/unpark", dependencies=ADMIN)
def unpark_delivery(delivery_id: str, ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    return _ok(svc.retry_delivery(ctx, delivery_id))


@router.get("/ownership")
def ownership(p: Any = Depends(mfg_principal), ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    """Read-only system of record for every plant role (ERP-owned indicators, 4.4)."""
    return _ok(svc.ownership(ctx))
