"""Payees, quotes, payouts, batches and receipts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..config import Config
from ..core.auth import validate_wallet
from ..core.errors import NOT_FOUND, VALIDATION, NairaError, is_error_code
from ..core.ports import ChainPort, DeskPort
from ..core.store import Store
from ..core.timeutil import now_epoch
from . import services
from .deps import (
    get_chain,
    get_config,
    get_desk,
    get_payer,
    get_store,
    require_dev_auth,
    same_payer_or_dev,
)
from .schemas import (
    BatchCreate,
    BatchResponse,
    PayeeCreate,
    PayeeOut,
    PayoutCreate,
    PayoutOut,
    PayoutResponse,
    PayoutSubmit,
    PayoutTxResponse,
    QuoteCreate,
    QuoteOut,
    VaultPayRequest,
    ReceiptOut,
)

router = APIRouter(tags=["money"])


# ------------------------------------------------------------------- payees
@router.get("/v1/payees", response_model=list[PayeeOut])
def list_payees(
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> list[object]:
    return store.payees.list(payer)


@router.post("/v1/payees", response_model=PayeeOut)
def create_payee(
    payload: PayeeCreate,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> object:
    wallet = validate_wallet(payload.wallet)
    existing = store.payees.find_by_wallet(payer, wallet)
    if existing is not None:
        raise NairaError(
            VALIDATION,
            "a payee with this wallet already exists",
            detail={"payee_id": existing.id},
        )
    return store.payees.create(
        payer=payer,
        name=payload.name,
        wallet=wallet,
        allowlisted=payload.allowlisted,
    )


# ------------------------------------------------------------------- quotes
@router.post("/v1/quotes", response_model=QuoteOut)
def create_quote(
    payload: QuoteCreate,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> object:
    return services.create_quote(
        store=store,
        config=config,
        desk=desk,
        payer=payer,
        payee_id=payload.payee_id,
        amount_in_usdc=payload.amount_in_usdc,
    )


# ------------------------------------------------------------------ payouts
@router.post("/v1/payouts", response_model=PayoutResponse)
def create_payout(
    payload: PayoutCreate,
    request: Request,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
    chain: Annotated[ChainPort, Depends(get_chain)],
) -> dict[str, object]:
    if payload.auto_submit:
        # Auto-submit signs with the test key; local dev only.
        require_dev_auth(request, config)
    result = services.create_payout(
        store=store,
        config=config,
        desk=desk,
        chain=chain,
        payer=payer,
        quote_id=payload.quote_id,
        auto_submit=payload.auto_submit,
    )
    return {
        "payout": result.payout,
        "unsigned_tx": result.unsigned_tx,
        "receipt": result.receipt,
    }


# Declared before ``/v1/payouts/{payout_id}`` so "batch" is never read as an id.
@router.post("/v1/payouts/batch", response_model=BatchResponse)
def create_batch(
    payload: BatchCreate,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> dict[str, object]:
    batch_id, results = services.create_batch(
        store=store,
        config=config,
        desk=desk,
        payer=payer,
        quote_ids=payload.quote_ids,
    )
    return {
        "batch_id": batch_id,
        "payouts": [result.payout for result in results],
        "unsigned_txs": [result.unsigned_tx for result in results],
    }


@router.get("/v1/payouts", response_model=list[PayoutOut])
def list_payouts(
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    payer_query: Annotated[str | None, Query(alias="payer")] = None,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[object]:
    target = (
        same_payer_or_dev(payer, payer_query, config) if payer_query else payer
    )
    if status is not None:
        from ..core.models import PayoutStatus

        try:
            status = PayoutStatus(status).value
        except ValueError:
            raise NairaError(
                VALIDATION,
                "unknown payout status",
                detail={"status": status},
            ) from None
    return store.payouts.list(target, status=status, limit=limit)


@router.get("/v1/payouts/{payout_id}", response_model=PayoutOut)
def get_payout(
    payout_id: str,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> object:
    payout = store.payouts.get_for_payer(payout_id, payer)
    if payout is None:
        raise NairaError(NOT_FOUND, "payout not found", detail={"payout_id": payout_id})
    return payout


@router.get("/v1/payouts/{payout_id}/transaction", response_model=PayoutTxResponse)
def get_payout_transaction(
    payout_id: str,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> dict[str, object]:
    """Hand a signed-in payer the transaction built for their own payout.

    The bot builds a payout on Telegram, but only the wallet can sign it. This
    endpoint lets the payer app pick that exact transaction up again, so the
    bot can hand out a link instead of a dead end.
    """

    from ..core.models import PayoutStatus

    payout = store.payouts.get_for_payer(payout_id, payer)
    if payout is None:
        raise NairaError(NOT_FOUND, "payout not found", detail={"payout_id": payout_id})
    if payout.status != PayoutStatus.BUILT or not payout.unsigned_tx:
        raise NairaError(
            VALIDATION,
            "this payout has no transaction waiting to be signed",
            status=409,
            detail={"payout_id": payout_id, "status": payout.status.value},
        )
    return {"payout": payout, "unsigned_tx": payout.unsigned_tx}


@router.post("/v1/payouts/{payout_id}/submit", response_model=PayoutResponse)
def submit_payout(
    payout_id: str,
    payload: PayoutSubmit,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> dict[str, object]:
    result = services.submit_payout(
        store=store,
        config=config,
        desk=desk,
        payer=payer,
        payout_id=payout_id,
        signed_tx=payload.signed_tx,
    )
    return {
        "payout": result.payout,
        "unsigned_tx": result.unsigned_tx,
        "receipt": result.receipt,
    }


# ----------------------------------------------------------------- receipts
@router.get("/v1/receipts/{receipt_id}", response_model=ReceiptOut)
def get_receipt(
    receipt_id: str,
    _payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> object:
    receipt = store.receipts.get(receipt_id)
    if receipt is None:
        raise NairaError(
            NOT_FOUND, "receipt not found", detail={"receipt_id": receipt_id}
        )
    return receipt


__all__ = ["router"]

# --------------------------------------------------------------------- vault
@router.get("/v1/vault")
def get_vault(
    chain: Annotated[ChainPort, Depends(get_chain)],
) -> dict[str, object]:
    """The configured mandate vault, as the chain adapter sees it."""

    health = chain.health()
    return {
        "ok": True,
        "configured": bool(health.get("vault_configured")),
        "cluster": health.get("cluster"),
        "mandate": health.get("mandate"),
        "owner": health.get("owner"),
        "vault_token": health.get("vault_token"),
        "tracker": health.get("tracker"),
        "attestation": health.get("attestation"),
        "agent_mode": "vault",
    }


@router.post("/v1/vault/pay")
def pay_from_vault(
    payload: VaultPayRequest,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> dict[str, object]:
    """Run one vault payout through the same policy engine as the agent.

    This is the explicit user-confirmed path. The LLM is not involved: the
    payee and amount are pinned here, the policy is checked, and the chain
    adapter builds/submits in vault mode. The on-chain guard remains the final
    authority.
    """

    from ..agent.tools import ToolContext, ToolError, execute_decision

    ctx = ToolContext(
        payer=payer,
        store=store,
        desk=desk,
        config=config,
        payee_id=payload.payee_id,
        amount_in_usdc=payload.amount_usdc,
        now=now_epoch(),
    )
    try:
        result = execute_decision(ctx, "pay_vault", {"reason": "confirmed in Telegram"})
    except ToolError as exc:
        raise NairaError(
            exc.code if is_error_code(exc.code) else VALIDATION,
            exc.message,
            status=409,
            detail={"tool_code": exc.code, **(exc.detail or {})},
        ) from exc

    return {
        "ok": result.ok,
        "action": result.action,
        "code": result.code,
        "message": result.message,
        "txid": result.txid,
        "quote": dict(result.quote) if result.quote is not None else None,
        "data": result.data,
    }
