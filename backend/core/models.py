"""Domain models, enums and money math.

Amounts are integer base units with 6 decimals. Rates are integer micro NGN per
USD. No function in this module accepts or returns a float for money.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from typing import Any, Iterator

MICRO = 1_000_000
BASE_UNITS = 1_000_000


def new_id(prefix: str) -> str:
    """Opaque, sortable-enough identifier with a readable prefix."""

    return f"{prefix}_{secrets.token_hex(12)}"


def memo_hash(memo: str) -> str:
    return hashlib.sha256(memo.encode("utf-8")).hexdigest()


def cngn_for_usdc(amount_in_usdc: int, rate_micro: int) -> int:
    """Convert USDC base units to cNGN base units at an integer micro rate.

    ``(amount / 1e6 USD) * (rate_micro / 1e6 NGN/USD) * 1e6 cNGN`` simplifies to
    ``amount * rate_micro / 1e6``. Integer division floors, so the desk never
    over-promises by a base unit.
    """

    if amount_in_usdc < 0 or rate_micro < 0:
        raise ValueError("amount and rate must be non-negative")
    return amount_in_usdc * rate_micro // MICRO


def spread_fee_usdc(amount_in_usdc: int, spread_bps: int) -> int:
    """The desk's margin expressed in USDC base units (shown, not deducted)."""

    if amount_in_usdc < 0 or spread_bps < 0:
        raise ValueError("amount and spread must be non-negative")
    return amount_in_usdc * spread_bps // 10_000


def min_out_for(amount_out_cngn: int, tolerance_bps: int) -> int:
    """Minimum acceptable cNGN out, floored, given a tolerance in bps."""

    if amount_out_cngn < 0:
        raise ValueError("amount must be non-negative")
    return amount_out_cngn * tolerance_bps // 10_000


class QuoteStatus(StrEnum):
    LIVE = "live"
    USED = "used"
    EXPIRED = "expired"


class PayoutStatus(StrEnum):
    QUOTED = "quoted"
    BUILT = "built"
    SIGNED = "signed"
    SUBMITTED = "submitted"
    SETTLED = "settled"
    FAILED = "failed"
    HELD = "held"
    UNKNOWN = "unknown"


class ReceiptStatus(StrEnum):
    VERIFIED = "verified"
    MISMATCH = "mismatch"
    UNVERIFIED = "unverified"


# Allowed payout transitions. ``unknown`` is never retried automatically: it can
# only be resolved to settled/failed after a human or a verification pass checks
# the chain.
PAYOUT_TRANSITIONS: dict[PayoutStatus, frozenset[PayoutStatus]] = {
    PayoutStatus.QUOTED: frozenset(
        {PayoutStatus.BUILT, PayoutStatus.HELD, PayoutStatus.FAILED}
    ),
    PayoutStatus.BUILT: frozenset(
        {
            PayoutStatus.SIGNED,
            PayoutStatus.SUBMITTED,
            PayoutStatus.HELD,
            PayoutStatus.FAILED,
            PayoutStatus.UNKNOWN,
        }
    ),
    PayoutStatus.SIGNED: frozenset(
        {PayoutStatus.SUBMITTED, PayoutStatus.FAILED, PayoutStatus.UNKNOWN}
    ),
    PayoutStatus.SUBMITTED: frozenset(
        {PayoutStatus.SETTLED, PayoutStatus.FAILED, PayoutStatus.UNKNOWN}
    ),
    PayoutStatus.SETTLED: frozenset(),
    PayoutStatus.FAILED: frozenset(),
    PayoutStatus.HELD: frozenset(
        {PayoutStatus.BUILT, PayoutStatus.FAILED, PayoutStatus.UNKNOWN}
    ),
    PayoutStatus.UNKNOWN: frozenset({PayoutStatus.SETTLED, PayoutStatus.FAILED}),
}

TERMINAL_PAYOUT_STATUSES = frozenset(
    {PayoutStatus.SETTLED, PayoutStatus.FAILED}
)

# Statuses that reserve part of the weekly cap: money has moved or may have.
SPEND_STATUSES = (
    PayoutStatus.BUILT.value,
    PayoutStatus.SIGNED.value,
    PayoutStatus.SUBMITTED.value,
    PayoutStatus.SETTLED.value,
    PayoutStatus.UNKNOWN.value,
)

# A built payout that nobody signed is not money spent. It reserves the cap only
# briefly (long enough to sign and submit), then the reservation is released.
UNSIGNED_BUILD_TTL_SECONDS = 15 * 60


def can_transition(current: PayoutStatus | str, nxt: PayoutStatus | str) -> bool:
    current_status = PayoutStatus(current)
    next_status = PayoutStatus(nxt)
    return next_status in PAYOUT_TRANSITIONS[current_status]


def assert_transition(current: PayoutStatus | str, nxt: PayoutStatus | str) -> None:
    if not can_transition(current, nxt):
        raise ValueError(f"invalid payout transition: {current} -> {nxt}")


class _MappingMixin:
    """Let domain objects be read like dicts by adapters from other agents."""

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def keys(self) -> Iterator[str]:
        return (f.name for f in fields(self))  # type: ignore[arg-type]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)  # type: ignore[arg-type]


@dataclass(slots=True)
class Payee(_MappingMixin):
    id: str
    name: str
    wallet: str
    allowlisted: bool
    created_at: str
    # Extra: payees are scoped to the payer that saved them. The contract model
    # predates multi-payer separation; this field is additive.
    payer: str = ""


@dataclass(slots=True)
class Quote(_MappingMixin):
    id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    rate_micro: int
    amount_out_cngn: int
    min_out_cngn: int
    fee_usdc: int
    spread_bps: int
    expires_at: int
    desk: str
    status: QuoteStatus = QuoteStatus.LIVE
    created_at: str = ""
    # The rate the payer actually receives after the spread. ``rate_micro`` is
    # the desk's source rate (what the receipt binds).
    rate_out_micro: int = 0

    @property
    def quote_id(self) -> str:
        """Alias used by B2's desk adapter."""

        return self.id

    @property
    def expires_at_epoch(self) -> int:
        """Alias used by B2's desk adapter for the firm-quote window."""

        return self.expires_at

    def is_expired(self, now_epoch: int) -> bool:
        return now_epoch >= self.expires_at


@dataclass(slots=True)
class Payout(_MappingMixin):
    id: str
    quote_id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    amount_out_cngn: int
    status: PayoutStatus
    txid: str | None = None
    receipt_id: str | None = None
    error_code: str | None = None
    created_at: str = ""
    updated_at: str = ""
    # Extras used by the API/worker, not part of the public contract.
    unsigned_tx: str | None = None
    batch_id: str | None = None
    memo: str | None = None
    memo_hash: str | None = None


@dataclass(slots=True)
class Receipt(_MappingMixin):
    id: str
    payout_id: str
    txid: str
    memo_hash: str
    memo: str
    legs: list[dict[str, Any]] = field(default_factory=list)
    slot: int = 0
    verified: bool = False
    created_at: str = ""


@dataclass(slots=True)
class Rule(_MappingMixin):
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
    created_at: str = ""
    active: bool = True


@dataclass(slots=True)
class DeskState(_MappingMixin):
    usdc: int
    cngn: int
    rate_micro: int
    spread_bps: int
    max_usdc: int
    paused: bool
    updated_at: str


def receipt_memo(
    *,
    receipt_id: str,
    payout_id: str,
    payer: str,
    recipient: str,
    usdc: int,
    cngn: int,
    rate_micro: int,
    nonce: int | str,
    created_at: str,
    desk: str = "",
) -> str:
    """Canonical receipt memo used when the adapter does not supply one."""

    payload = {
        "v": 1,
        "kind": "nairarail.receipt",
        "receipt_id": receipt_id,
        "payout_id": payout_id,
        "payer": payer,
        "recipient": recipient,
        "desk": desk,
        "usdc": usdc,
        "cngn": cngn,
        "rate_micro": rate_micro,
        "nonce": nonce,
        "created_at": created_at,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


__all__ = [
    "BASE_UNITS",
    "MICRO",
    "PAYOUT_TRANSITIONS",
    "Payout",
    "PayoutStatus",
    "Payee",
    "Quote",
    "QuoteStatus",
    "Receipt",
    "ReceiptStatus",
    "Rule",
    "SPEND_STATUSES",
    "TERMINAL_PAYOUT_STATUSES",
    "UNSIGNED_BUILD_TTL_SECONDS",
    "DeskState",
    "assert_transition",
    "can_transition",
    "cngn_for_usdc",
    "memo_hash",
    "min_out_for",
    "new_id",
    "receipt_memo",
    "spread_fee_usdc",
]
