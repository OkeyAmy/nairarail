"""Public routes: receipt JSON, receipt page and metrics.

Mounted by B1 with ``app.include_router(router)``. No authentication on any
route here -- the receipt is public by design.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse

from . import store, templates, verify

router = APIRouter(tags=["public"])

PUBLIC_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _error(
    status_code: int, code: str, message: str, detail: str | None = None
) -> JSONResponse:
    body: dict[str, Any] = {"ok": False, "code": code, "message": message}
    if detail:
        body["detail"] = detail
    return JSONResponse(status_code=status_code, content=body, headers=PUBLIC_HEADERS)


def _receipt_payload(view: dict[str, Any]) -> dict[str, Any]:
    """Serialisable receipt. Mirrors the store shape plus display joins."""
    rate_value = view.get("rate_value")
    rate_is_micro = view.get("rate_source") == "quote"
    return {
        "id": view.get("id"),
        "payout_id": view.get("payout_id"),
        "txid": view.get("txid"),
        "slot": view.get("slot"),
        "memo": verify.memo_text(view.get("memo")),
        "memo_json": view.get("memo_json"),
        "memo_hash": view.get("memo_hash"),
        "legs": view.get("legs") or [],
        "verified": view.get("verified"),
        "created_at": view.get("created_at"),
        "payer": view.get("payer"),
        "recipient": view.get("recipient"),
        "payee_name": view.get("payee_name"),
        "amount_in_usdc": view.get("amount_in_usdc"),
        "amount_out_cngn": view.get("amount_out_cngn"),
        "rate": rate_value,
        "rate_micro": rate_value if rate_is_micro else None,
        "rate_source": view.get("rate_source"),
        "fee_usdc": view.get("fee_usdc"),
        "spread_bps": view.get("spread_bps"),
        "min_out_cngn": view.get("min_out_cngn"),
        "payout_status": view.get("payout_status"),
        "desk": view.get("desk"),
    }


@router.get("/v1/public/receipts/{receipt_id}")
def public_receipt(receipt_id: str) -> Any:
    """Public receipt JSON. Looks up by receipt id, payout id or txid."""
    try:
        view = store.load_receipt_view(receipt_id)
    except store.StoreUnavailable as exc:
        return _error(
            503,
            "UNAVAILABLE",
            "The receipt store is not available.",
            str(exc),
        )

    if view is None:
        return _error(
            404,
            "NOT_FOUND",
            f"No receipt with id {receipt_id}.",
        )

    receipt = _receipt_payload(view)
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "receipt": receipt,
            "verify_url": f"/r/{receipt['id']}",
        },
        headers=PUBLIC_HEADERS,
    )


@router.get("/r/{receipt_id}", response_class=HTMLResponse)
def receipt_page(receipt_id: str) -> HTMLResponse:
    """HTML receipt: recompute the memo hash and check it against the chain."""
    try:
        view = store.load_receipt_view(receipt_id)
    except store.StoreUnavailable as exc:
        return HTMLResponse(
            templates.render_store_unavailable(str(exc)),
            status_code=503,
            headers=PUBLIC_HEADERS,
        )

    if view is None:
        return HTMLResponse(
            templates.render_not_found(receipt_id),
            status_code=404,
            headers=PUBLIC_HEADERS,
        )

    verification = verify.verify_receipt(view)
    return HTMLResponse(
        templates.render_receipt(view, verification),
        status_code=200,
        headers=PUBLIC_HEADERS,
    )


@router.get("/v1/metrics", include_in_schema=False)
def metrics() -> JSONResponse:
    """Counters from SQLite: payees, quotes, payouts by status, receipts, volume."""
    snapshot = store.metrics_snapshot()
    return JSONResponse(status_code=200, content=snapshot, headers=PUBLIC_HEADERS)


@router.get("/v1/public/metrics", operation_id="public_metrics_snapshot")
def public_metrics() -> JSONResponse:
    """Alias used when another router already owns ``/v1/metrics``.

    B1's API registers a ``/v1/metrics`` from its own store service. FastAPI
    resolves duplicate paths first-registered-first, so this alias keeps the
    public router's SQLite counters reachable either way.
    """
    return metrics()
