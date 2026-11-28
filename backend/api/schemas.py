"""Request/response schemas.

Money fields are strict integers so a JSON float or boolean cannot sneak into a
base-unit amount. Semantic wallet validation happens in the service layer so the
error carries the contract's ``VALIDATION`` code.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.timeutil import parse_epoch

BASE58 = r"^[1-9A-HJ-NP-Za-km-z]{32,44}$"

Wallet = Annotated[str, Field(min_length=32, max_length=44, pattern=BASE58)]
PositiveAmount = Annotated[int, Field(strict=True, gt=0)]
NonNegative = Annotated[int, Field(strict=True, ge=0)]
NonEmpty = Annotated[str, Field(min_length=1)]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True, from_attributes=True)


class ErrorModel(ApiModel):
    ok: bool = False
    code: str
    message: str
    detail: Any | None = None


# ------------------------------------------------------------------- health
class HealthResponse(ApiModel):
    ok: bool
    cluster: str
    version: str


# --------------------------------------------------------------------- auth
class NonceRequest(ApiModel):
    wallet: Wallet


class NonceResponse(ApiModel):
    nonce: str
    message: str
    expires_at: int


class VerifyRequest(ApiModel):
    wallet: Wallet
    signature: NonEmpty
    nonce: NonEmpty


class VerifyResponse(ApiModel):
    token: str
    payer: str


# ------------------------------------------------------------------- payees
class PayeeCreate(ApiModel):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    wallet: Wallet
    allowlisted: bool = True


class PayeeOut(ApiModel):
    id: str
    name: str
    wallet: str
    allowlisted: bool
    created_at: str


# ------------------------------------------------------------------- quotes
class QuoteCreate(ApiModel):
    payee_id: NonEmpty
    amount_in_usdc: PositiveAmount


class QuoteOut(ApiModel):
    id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    rate_micro: int
    rate_out_micro: int | None = None
    amount_out_cngn: int
    min_out_cngn: int
    fee_usdc: int
    spread_bps: int
    expires_at: int
    desk: str
    status: str
    created_at: str | None = None


# ------------------------------------------------------------------ payouts
class PayoutCreate(ApiModel):
    quote_id: NonEmpty
    auto_submit: bool = False


class PayoutOut(ApiModel):
    id: str
    quote_id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    amount_out_cngn: int
    status: str
    txid: str | None = None
    receipt_id: str | None = None
    error_code: str | None = None
    created_at: str
    updated_at: str


class PayoutSubmit(ApiModel):
    signed_tx: NonEmpty


class PayoutResponse(ApiModel):
    payout: PayoutOut
    unsigned_tx: str | None = None
    receipt: "ReceiptOut | None" = None


class PayoutTxResponse(ApiModel):
    """The exact transaction a payer still has to sign, plus its payout."""

    payout: PayoutOut
    unsigned_tx: str | None = None


class VaultPayRequest(ApiModel):
    """One policy-checked payout from the payer's mandate vault."""

    payee_id: NonEmpty
    amount_usdc: PositiveAmount


class VaultSetupRequest(ApiModel):
    """Owner-signed mandate creation for the authenticated payer."""

    payee_id: NonEmpty
    per_tx_max_usdc: PositiveAmount = 5_000_000
    window_cap_usdc: PositiveAmount = 10_000_000
    approval_threshold_usdc: NonNegative = 0


class VaultDepositRequest(ApiModel):
    amount_usdc: PositiveAmount


class VaultFinalizeRequest(ApiModel):
    mandate: NonEmpty
    vault_token: NonEmpty
    tracker: NonEmpty
    attestation: NonEmpty
    agent: NonEmpty
    code_hash: str | None = None


class BatchCreate(ApiModel):
    quote_ids: Annotated[list[str], Field(min_length=1, max_length=100)]


class BatchResponse(ApiModel):
    batch_id: str
    payouts: list[PayoutOut]
    unsigned_txs: list[str | None]


# ----------------------------------------------------------------- receipts
class ReceiptOut(ApiModel):
    id: str
    payout_id: str
    txid: str
    memo_hash: str
    memo: str
    legs: list[dict[str, Any]]
    slot: int
    verified: bool
    created_at: str | None = None


# -------------------------------------------------------------------- rules
class RuleIn(ApiModel):
    per_payout_cap_usdc: PositiveAmount | None = None
    weekly_cap_usdc: PositiveAmount | None = None
    min_rate_micro: NonNegative = 0
    approval_threshold_usdc: NonNegative = 0
    payee_allowlist: list[str] = Field(default_factory=list)
    expires_at: int | str | None = None
    signature: str | None = None

    @field_validator("expires_at", mode="before")
    @classmethod
    def _parse_expiry(cls, value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            return parse_epoch(value)
        except (ValueError, TypeError) as exc:
            raise ValueError("expires_at must be epoch seconds or ISO-8601") from exc


class RuleOut(ApiModel):
    id: str
    payer: str
    per_payout_cap_usdc: int
    weekly_cap_usdc: int
    min_rate_micro: int
    approval_threshold_usdc: int
    payee_allowlist: list[str]
    expires_at: int | None
    version: int
    signature: str | None = None
    created_at: str | None = None
    active: bool = True


# --------------------------------------------------------------------- desk
class DeskQuoteRequest(ApiModel):
    amount_in_usdc: PositiveAmount


class DeskStateOut(ApiModel):
    usdc: int
    cngn: int
    rate_micro: int
    spread_bps: int
    max_usdc: int
    paused: bool
    updated_at: str


class DeskFillRequest(ApiModel):
    payer: Wallet
    recipient: Wallet
    usdc: PositiveAmount
    cngn: PositiveAmount
    nonce: int | str | None = None


class DeskFillResponse(ApiModel):
    unsigned_tx: str | None = None
    tx_base64: str | None = None


class BalancesResponse(ApiModel):
    usdc: int
    cngn: int


class ConfigResponse(ApiModel):
    cluster: str
    usdc_mint: str
    cngn_mint: str
    mints: dict[str, str]
    desk: str
    dev_mode: bool
    platform_max_payout_usdc: int
    platform_weekly_cap_usdc: int
    rate_fallback_micro: int
    spread_bps: int
    version: str


class RateResponse(ApiModel):
    ok: bool = True
    rate_micro: int
    rate_out_micro: int
    source: str
    at: int | None = None
    stale: bool
    spread_bps: int
    expires_at: int | None = None
    desk: str


PayoutResponse.model_rebuild()

__all__ = [
    "ApiModel",
    "BalancesResponse",
    "BatchCreate",
    "BatchResponse",
    "ConfigResponse",
    "DeskFillRequest",
    "DeskFillResponse",
    "DeskQuoteRequest",
    "DeskStateOut",
    "ErrorModel",
    "HealthResponse",
    "NonceRequest",
    "NonceResponse",
    "PayeeCreate",
    "PayeeOut",
    "PayoutCreate",
    "PayoutOut",
    "PayoutResponse",
    "PayoutSubmit",
    "QuoteCreate",
    "QuoteOut",
    "RateResponse",
    "ReceiptOut",
    "RuleIn",
    "RuleOut",
    "VerifyRequest",
    "VerifyResponse",
]
