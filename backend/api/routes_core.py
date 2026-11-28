"""Health, config, auth and balances."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from ..config import Config
from ..core.auth import AuthService
from ..core.ports import DeskPort
from . import services
from .deps import get_auth, get_config, get_desk, get_payer, same_payer_or_dev
from .schemas import (
    BalancesResponse,
    ConfigResponse,
    HealthResponse,
    NonceRequest,
    NonceResponse,
    RateResponse,
    VerifyRequest,
    VerifyResponse,
)

router = APIRouter(tags=["core"])


@router.get("/health", response_model=HealthResponse)
def health(config: Annotated[Config, Depends(get_config)]) -> dict[str, object]:
    return {"ok": True, "cluster": config.cluster, "version": config.version}


@router.get("/v1/config", response_model=ConfigResponse)
def public_config(config: Annotated[Config, Depends(get_config)]) -> dict[str, object]:
    return config.public_dict()


@router.get("/v1/rate", response_model=RateResponse)
def public_rate(
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
) -> dict[str, object]:
    """Live desk/source rate. Public by design; no payer auth."""

    return services.get_live_rate(config, desk)


@router.post("/v1/auth/nonce", response_model=NonceResponse)
def auth_nonce(
    payload: NonceRequest,
    auth: Annotated[AuthService, Depends(get_auth)],
) -> dict[str, object]:
    challenge = auth.issue_nonce(payload.wallet)
    return challenge.to_dict()


@router.post("/v1/auth/verify", response_model=VerifyResponse)
def auth_verify(
    payload: VerifyRequest,
    auth: Annotated[AuthService, Depends(get_auth)],
) -> dict[str, object]:
    token, payer = auth.verify(
        wallet=payload.wallet, signature=payload.signature, nonce=payload.nonce
    )
    return {"token": token, "payer": payer}


@router.get("/v1/balances", response_model=BalancesResponse)
def balances(
    payer: Annotated[str, Depends(get_payer)],
    config: Annotated[Config, Depends(get_config)],
    desk: Annotated[DeskPort, Depends(get_desk)],
    wallet: Annotated[str | None, Query()] = None,
) -> dict[str, int]:
    target = same_payer_or_dev(payer, wallet, config) if wallet else payer
    return services.get_balances(desk, target)


# ``GET /v1/metrics`` is owned by B5's public router. B1 must not register it
# first or FastAPI's first-match routing hides the public counters shape.


__all__ = ["router"]
