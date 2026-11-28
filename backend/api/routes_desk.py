"""Rules and the operator-facing desk endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..config import Config
from ..core.auth import validate_wallet
from ..core.ports import ChainPort, DeskPort
from ..core.store import Store
from . import services
from .deps import get_chain, get_config, get_desk, get_payer, get_store
from .schemas import (
    DeskFillRequest,
    DeskFillResponse,
    DeskQuoteRequest,
    DeskStateOut,
    QuoteOut,
    RuleIn,
    RuleOut,
)

router = APIRouter(tags=["rules", "desk"])


# -------------------------------------------------------------------- rules
@router.get("/v1/rules", response_model=list[RuleOut])
def list_rules(
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> list[object]:
    return store.rules.list(payer)


@router.post("/v1/rules", response_model=RuleOut)
def create_rule(
    payload: RuleIn,
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
    config: Annotated[Config, Depends(get_config)],
) -> object:
    return services.create_rule(
        store,
        config,
        payer=payer,
        per_payout_cap_usdc=payload.per_payout_cap_usdc,
        weekly_cap_usdc=payload.weekly_cap_usdc,
        min_rate_micro=payload.min_rate_micro,
        approval_threshold_usdc=payload.approval_threshold_usdc,
        payee_allowlist=payload.payee_allowlist,
        expires_at=payload.expires_at,
        signature=payload.signature,
    )


@router.post("/v1/rules/pause", response_model=RuleOut)
def pause_rule(
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> object:
    """Pause the current rule. No money moves and no caps change."""

    return services.pause_rule(store, payer)


@router.post("/v1/rules/resume", response_model=RuleOut)
def resume_rule(
    payer: Annotated[str, Depends(get_payer)],
    store: Annotated[Store, Depends(get_store)],
) -> object:
    """Resume the paused rule without creating a new version."""

    return services.resume_rule(store, payer)


# --------------------------------------------------------------------- desk
@router.get("/v1/desk/state", response_model=DeskStateOut)
def desk_state(
    _payer: Annotated[str, Depends(get_payer)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> object:
    return services.get_desk_state(config, desk)


@router.post("/v1/desk/quote", response_model=QuoteOut)
def desk_quote(
    payload: DeskQuoteRequest,
    _payer: Annotated[str, Depends(get_payer)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> object:
    return services.desk_quote(config, desk, payload.amount_in_usdc)


@router.post("/v1/desk/fill", response_model=DeskFillResponse)
def desk_fill(
    payload: DeskFillRequest,
    _payer: Annotated[str, Depends(get_payer)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
    chain: Annotated[ChainPort, Depends(get_chain)],
) -> dict[str, str]:
    payer = validate_wallet(payload.payer, field="payer")
    recipient = validate_wallet(payload.recipient, field="recipient")
    unsigned_tx = services.build_desk_fill(
        config=config,
        desk=desk,
        chain=chain,
        payer=payer,
        recipient=recipient,
        usdc=payload.usdc,
        cngn=payload.cngn,
        nonce=payload.nonce,
    )
    return {"unsigned_tx": unsigned_tx, "tx_base64": unsigned_tx}


__all__ = ["router"]
