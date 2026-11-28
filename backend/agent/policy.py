"""Pre-flight policy for the autonomous payout agent.

This is a **pre-check**, not the authority. The on-chain mandate guard remains
the final decision: even a bug here cannot spend beyond the vault's signed caps.
The policy mirrors the API's checks in ``backend.api.services`` and adds the
agent-specific rules:

* the payer's latest rule must exist, be active and unexpired;
* the payee must be allowlisted on the payee row **and** on the rule (when the
  rule carries a non-empty allowlist);
* the amount is positive and within ``min(rule, platform ceiling)`` per payout
  and per week;
* the quoted rate is at or above the rule's minimum;
* over the approval threshold means an explicit ``hold``, never a payment;
* the destination is always the stored payee wallet — never a model-supplied
  address;
* one payout per run;
* an unresolved ``unknown`` outcome for the same payee and amount blocks another
  automatic attempt.

Amounts are integer base units (6 decimals); rates are integer micro NGN/USD.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

# Reasons the agent can journal for a hold. They are stable strings so an
# operator can grep the journal and the tests can assert on them.
REASON_ALLOWED = "ALLOWED"
REASON_RULE_MISSING = "RULE_MISSING"
REASON_RULE_INACTIVE = "RULE_INACTIVE"
REASON_RULE_EXPIRED = "RULE_EXPIRED"
REASON_PAYEE_MISSING = "PAYEE_NOT_FOUND"
REASON_PAYEE_NOT_ALLOWED = "PAYEE_NOT_ALLOWED"
REASON_AMOUNT_INVALID = "AMOUNT_INVALID"
REASON_OVER_CAP = "OVER_CAP"
REASON_RATE_TOO_LOW = "RATE_TOO_LOW"
REASON_RATE_UNAVAILABLE = "RATE_UNAVAILABLE"
REASON_QUOTE_MISSING = "QUOTE_REQUIRED"
REASON_QUOTE_INVALID = "QUOTE_INVALID"
REASON_APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
REASON_DESTINATION = "DESTINATION_NOT_ALLOWED"
REASON_ONE_ACTION = "ONE_PAYOUT_PER_RUN"
REASON_UNKNOWN_PENDING = "UNKNOWN_OUTCOME_PENDING"

_B58 = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a dataclass/model or a mapping."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


# Backwards-compatible private alias used inside this module.
_get = get_field


def is_base58_pubkey(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 32 <= len(value) <= 44
        and all(ch in _B58 for ch in value)
    )


def platform_caps(config: Any) -> tuple[int, int]:
    """Platform per-payout and weekly ceilings in base units."""
    per = int(_get(config, "max_payout_usdc", 0) or 0)
    weekly = int(_get(config, "weekly_cap_usdc", 0) or 0)
    return per, weekly


def effective_per_payout_cap(rule: Any, config: Any) -> int:
    """``min(rule, platform)``; the platform ceiling always applies."""
    rule_cap = int(_get(rule, "per_payout_cap_usdc", 0) or 0)
    platform_cap, _ = platform_caps(config)
    if platform_cap <= 0:
        # A missing platform ceiling fails closed rather than opening up.
        return 0
    if rule_cap <= 0:
        return 0
    return min(rule_cap, platform_cap)


def effective_weekly_cap(rule: Any, config: Any) -> int:
    rule_cap = int(_get(rule, "weekly_cap_usdc", 0) or 0)
    _, platform_cap = platform_caps(config)
    if platform_cap <= 0 or rule_cap <= 0:
        return 0
    return min(rule_cap, platform_cap)


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)
    quote: Mapping[str, Any] | None = None

    @property
    def code(self) -> str:
        return self.reason

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "allowed": self.allowed,
            "reason": self.reason,
            "message": self.message,
            "detail": dict(self.detail),
        }
        if self.quote is not None:
            out["quote"] = dict(self.quote)
        return out


def _deny(
    reason: str,
    message: str,
    *,
    quote: Mapping[str, Any] | None = None,
    **detail: Any,
) -> PolicyDecision:
    return PolicyDecision(
        allowed=False,
        reason=reason,
        message=message,
        detail={k: v for k, v in detail.items() if v is not None},
        quote=quote,
    )


def _allow(quote: Mapping[str, Any], **detail: Any) -> PolicyDecision:
    return PolicyDecision(
        allowed=True,
        reason=REASON_ALLOWED,
        message="within the payer's rule",
        detail={k: v for k, v in detail.items() if v is not None},
        quote=quote,
    )


def evaluate(
    *,
    rule: Any,
    payee: Any,
    amount_in_usdc: Any,
    quote: Mapping[str, Any] | None,
    spent_week_usdc: int = 0,
    config: Any,
    now: int | None = None,
    paid_this_run: bool = False,
    unresolved_unknown: bool = False,
) -> PolicyDecision:
    """Check one proposed vault payout.

    Returns a :class:`PolicyDecision`. ``allowed`` is only ``True`` when every
    check passes. Nothing in this function performs I/O or moves money.
    """
    if paid_this_run:
        return _deny(
            REASON_ONE_ACTION,
            "the agent already submitted one payout this run",
        )

    if rule is None:
        return _deny(REASON_RULE_MISSING, "payer has no active signed rule")
    if not bool(_get(rule, "active", True)):
        return _deny(REASON_RULE_INACTIVE, "payer's rule is not active")
    expires_at = _get(rule, "expires_at")
    if expires_at is not None:
        try:
            # No clock means the caller cannot prove the rule is live: fail closed.
            expired = int(now) >= int(expires_at) if now is not None else True
        except (TypeError, ValueError):
            expired = True
        if expired:
            return _deny(
                REASON_RULE_EXPIRED,
                "payer's rule has expired",
                expires_at=int(expires_at),
                now=int(now) if now is not None else None,
            )

    if payee is None:
        return _deny(REASON_PAYEE_MISSING, "payee is not known for this payer")
    if not bool(_get(payee, "allowlisted", False)):
        return _deny(
            REASON_PAYEE_NOT_ALLOWED,
            "payee is not allowlisted",
            payee_id=_get(payee, "id"),
        )
    allowlist = _get(rule, "payee_allowlist", None) or []
    payee_id = _get(payee, "id")
    if allowlist and payee_id not in allowlist:
        return _deny(
            REASON_PAYEE_NOT_ALLOWED,
            "payee is not on the signed allowlist",
            payee_id=payee_id,
            rule_id=_get(rule, "id"),
        )

    # The destination can only come from the stored payee row. A model cannot
    # supply one because no tool argument exists for it.
    wallet = _get(payee, "wallet")
    desk_wallet = _get(config, "desk_wallet")
    if not is_base58_pubkey(wallet):
        return _deny(
            REASON_DESTINATION,
            "payee has no valid base58 destination wallet",
            payee_id=payee_id,
        )
    if desk_wallet and wallet == desk_wallet:
        return _deny(
            REASON_DESTINATION,
            "payee wallet is the desk wallet",
            payee_id=payee_id,
        )

    if isinstance(amount_in_usdc, bool) or not isinstance(amount_in_usdc, int):
        return _deny(REASON_AMOUNT_INVALID, "amount must be an integer in base units")
    amount = int(amount_in_usdc)
    if amount <= 0:
        return _deny(REASON_AMOUNT_INVALID, "amount must be greater than zero")

    per_cap = effective_per_payout_cap(rule, config)
    if per_cap <= 0 or amount > per_cap:
        return _deny(
            REASON_OVER_CAP,
            "amount is above the per-payout cap",
            cap_type="per_payout",
            cap_usdc=per_cap,
            amount_usdc=amount,
        )

    weekly_cap = effective_weekly_cap(rule, config)
    spent = max(0, int(spent_week_usdc))
    if weekly_cap <= 0 or spent + amount > weekly_cap:
        return _deny(
            REASON_OVER_CAP,
            "amount is above the weekly cap",
            cap_type="weekly",
            cap_usdc=weekly_cap,
            spent_usdc=spent,
            amount_usdc=amount,
        )

    if unresolved_unknown:
        return _deny(
            REASON_UNKNOWN_PENDING,
            "an earlier payout for this payee and amount has an unknown outcome; "
            "it is never retried automatically",
            payee_id=payee_id,
            amount_usdc=amount,
        )

    if quote is None:
        return _deny(REASON_QUOTE_MISSING, "a firm quote is required before paying")

    quote_desk = quote.get("desk")
    if quote_desk is not None and desk_wallet and quote_desk != desk_wallet:
        return _deny(
            REASON_QUOTE_INVALID,
            "quote belongs to another desk",
            quote_desk=quote_desk,
            desk=desk_wallet,
        )

    rate = quote.get("rate_micro")
    if rate is None:
        rate = quote.get("rate")
    try:
        rate_micro = int(rate) if rate is not None else 0
    except (TypeError, ValueError):
        rate_micro = 0
    if rate_micro <= 0:
        return _deny(REASON_RATE_UNAVAILABLE, "quote has no usable rate")

    min_rate = int(_get(rule, "min_rate_micro", 0) or 0)
    if min_rate > 0 and rate_micro < min_rate:
        return _deny(
            REASON_RATE_TOO_LOW,
            "quoted rate is below the payer's minimum",
            rate_micro=rate_micro,
            min_rate_micro=min_rate,
            rule_id=_get(rule, "id"),
        )

    quoted_amount = quote.get("amount_in_usdc")
    if quoted_amount is not None:
        try:
            quoted_int = int(quoted_amount)
        except (TypeError, ValueError):
            quoted_int = -1
        if quoted_int != amount:
            return _deny(
                REASON_QUOTE_INVALID,
                "quote amount does not match the requested amount",
                quote_amount_usdc=quoted_int,
                amount_usdc=amount,
            )

    amount_out = quote.get("amount_out_cngn")
    try:
        amount_out_int = int(amount_out) if amount_out is not None else 0
    except (TypeError, ValueError):
        amount_out_int = 0
    if amount_out_int <= 0:
        return _deny(REASON_QUOTE_INVALID, "quote pays out no cNGN")

    min_out = quote.get("min_out_cngn")
    if min_out is not None:
        try:
            min_out_int = int(min_out)
        except (TypeError, ValueError):
            return _deny(REASON_QUOTE_INVALID, "quote min_out is not an integer")
        if min_out_int > amount_out_int:
            return _deny(
                REASON_QUOTE_INVALID,
                "quote min_out exceeds the quoted output",
                min_out_cngn=min_out_int,
                amount_out_cngn=amount_out_int,
            )

    threshold = int(_get(rule, "approval_threshold_usdc", 0) or 0)
    if threshold > 0 and amount > threshold:
        return _deny(
            REASON_APPROVAL_REQUIRED,
            "amount is above the payer's approval threshold; hold for the payer",
            threshold_usdc=threshold,
            amount_usdc=amount,
            rule_id=_get(rule, "id"),
        )

    return _allow(
        quote,
        amount_usdc=amount,
        rate_micro=rate_micro,
        per_payout_cap_usdc=per_cap,
        weekly_cap_usdc=weekly_cap,
        approval_threshold_usdc=threshold,
        payee_id=payee_id,
    )


def has_unresolved_unknown(
    payouts: Iterable[Any],
    *,
    payee_id: str,
    amount_in_usdc: int,
) -> bool:
    """Whether a prior ``unknown`` payout matches this payee and amount.

    Only a matching prior attempt blocks; unrelated payees can still be paid.
    The unknown row itself is never re-submitted anywhere in the agent.
    """
    for payout in payouts or ():
        status = str(_get(payout, "status", "") or "").lower()
        if status != "unknown":
            continue
        if str(_get(payout, "payee_id", "")) != payee_id:
            continue
        try:
            amount = int(_get(payout, "amount_in_usdc", 0) or 0)
        except (TypeError, ValueError):
            continue
        if amount == int(amount_in_usdc):
            return True
    return False


__all__ = [
    "PolicyDecision",
    "REASON_ALLOWED",
    "REASON_AMOUNT_INVALID",
    "REASON_APPROVAL_REQUIRED",
    "REASON_DESTINATION",
    "REASON_ONE_ACTION",
    "REASON_OVER_CAP",
    "REASON_PAYEE_MISSING",
    "REASON_PAYEE_NOT_ALLOWED",
    "REASON_QUOTE_INVALID",
    "REASON_QUOTE_MISSING",
    "REASON_RATE_TOO_LOW",
    "REASON_RATE_UNAVAILABLE",
    "REASON_RULE_EXPIRED",
    "REASON_RULE_INACTIVE",
    "REASON_RULE_MISSING",
    "REASON_UNKNOWN_PENDING",
    "effective_per_payout_cap",
    "effective_weekly_cap",
    "evaluate",
    "get_field",
    "has_unresolved_unknown",
    "is_base58_pubkey",
    "platform_caps",
]
