"""Business logic shared by the HTTP routes and the worker.

Everything here is synchronous. Money stays in integer base units throughout;
desk responses are normalized defensively because B2's adapter may use adjacent
key names.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Mapping, Sequence

from ..config import Config
from ..core.errors import (
    CHAIN_ERROR,
    DESK_INVENTORY,
    DESK_PAUSED,
    DEV_AUTH_DISABLED,
    ERROR_CODES,
    NOT_FOUND,
    OVER_CAP,
    PAYEE_NOT_ALLOWED,
    QUOTE_EXPIRED,
    RATE_TOO_LOW,
    RATE_UNAVAILABLE,
    RULES_REQUIRED,
    SIMULATION_FAILED,
    UNKNOWN_OUTCOME,
    VALIDATION,
    NairaError,
)
from ..core.models import (
    DeskState,
    Payee,
    Payout,
    PayoutStatus,
    Quote,
    QuoteStatus,
    Receipt,
    Rule,
    cngn_for_usdc,
    memo_hash as hash_memo,
    min_out_for,
    new_id,
    receipt_memo,
    spread_fee_usdc,
)
from ..core.ports import ChainPort, DeskPort
from ..core.store import Store
from ..core.timeutil import iso_seconds_ago, now_epoch, parse_epoch, utcnow_iso

logger = logging.getLogger("nairarail.api.services")

WEEK_SECONDS = 7 * 86_400


# ------------------------------------------------------------------ helpers
def _mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value):
        return asdict(value)
    for attr in ("to_dict", "as_dict"):
        method = getattr(value, attr, None)
        if callable(method):
            result = method()
            if isinstance(result, Mapping):
                return dict(result)
    if hasattr(value, "model_dump"):
        result = value.model_dump()
        if isinstance(result, Mapping):
            return dict(result)
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    raise NairaError(
        CHAIN_ERROR, f"unexpected port response type: {type(value).__name__}"
    )


def _first(data: Mapping[str, Any], names: Sequence[str], default: Any = None) -> Any:
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise NairaError(CHAIN_ERROR, "port returned a boolean where an amount was expected")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise NairaError(CHAIN_ERROR, "port returned a non-numeric amount") from None


def _rate_micro(data: Mapping[str, Any]) -> int:
    """Read the rate the desk quoted. The API never invents one."""

    explicit = _first(data, ("rate_micro", "rateMicro", "fx_rate_micro"))
    if explicit is not None:
        return _as_int(explicit)
    explicit_out = _first(data, ("rate_out_micro", "rate_out"))
    if explicit_out is not None:
        return _as_int(explicit_out)
    plain = _first(data, ("rate", "fx_rate", "price"))
    if plain is not None:
        value = _as_int(plain)
        # A "rate" below 1e6 is almost certainly NGN/USD, not micro.
        return value * 1_000_000 if 0 < value < 1_000_000 else value
    raise NairaError(
        RATE_UNAVAILABLE,
        "desk did not return a rate",
        detail={"source": "desk"},
    )


def _expires_at(data: Mapping[str, Any], config: Config, now: int) -> int:
    raw = _first(
        data,
        (
            "quote_expires_at",
            "expires_at_epoch",
            "expires_at",
            "expiry",
            "expires",
            "valid_until",
        ),
    )
    if raw is None:
        return now + config.quote_ttl_seconds
    if isinstance(raw, bool):
        raise NairaError(CHAIN_ERROR, "port returned a boolean expiry")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = int(raw)
        # Treat a small positive number as a relative TTL in seconds.
        if value < now and 0 < value <= 86_400:
            return now + value
        return value
    parsed = parse_epoch(str(raw), default=now + config.quote_ttl_seconds)
    return int(parsed if parsed is not None else now + config.quote_ttl_seconds)


def _payload_error(data: Mapping[str, Any], default: str = "desk refused the request") -> None:
    """Raise a typed error when an adapter returns an ``ok: false`` payload."""

    if data.get("ok") is False:
        code = data.get("code")
        message = str(data.get("message") or default)
        if isinstance(code, str) and code in ERROR_CODES:
            raise NairaError(code, message, detail=data.get("detail"))
        raise NairaError(CHAIN_ERROR, message, detail=data.get("detail"))
    if data.get("paused") is True:
        raise NairaError(DESK_PAUSED, "desk is paused")
    if data.get("inventory_ok") is False or data.get("available") is False:
        raise NairaError(DESK_INVENTORY, "desk inventory is short")


def _desk_quote(desk: DeskPort, amount_in_usdc: int) -> dict[str, Any]:
    data = _mapping(desk.quote(amount_in_usdc))
    _payload_error(data, "desk could not quote")
    return data


def _desk_build(desk: DeskPort, payer: str, recipient: str, quote: Quote) -> dict[str, Any]:
    data = _mapping(desk.build(payer, recipient, quote))
    _payload_error(data, "desk could not build the transaction")
    simulation = data.get("simulation")
    if isinstance(simulation, Mapping) and simulation.get("ok") is False:
        raise NairaError(
            SIMULATION_FAILED,
            "transaction simulation failed",
            detail={"reason": simulation.get("error") or simulation.get("message")},
        )
    if data.get("simulation_ok") is False:
        raise NairaError(SIMULATION_FAILED, "transaction simulation failed")
    return data


# ------------------------------------------------------------ payee / rules
def get_payee(store: Store, payer: str, payee_id: str) -> Payee:
    payee = store.payees.get(payee_id)
    if payee is None:
        raise NairaError(NOT_FOUND, "payee not found", detail={"payee_id": payee_id})
    if payee.payer and payee.payer != payer:
        # Do not disclose another payer's payee.
        raise NairaError(NOT_FOUND, "payee not found", detail={"payee_id": payee_id})
    return payee


def check_payee_allowed(payee: Payee, rule: Rule | None) -> None:
    if not payee.allowlisted:
        raise NairaError(
            PAYEE_NOT_ALLOWED,
            "payee is not allowlisted",
            detail={"payee_id": payee.id},
        )
    if rule is not None and rule.payee_allowlist:
        if payee.id not in rule.payee_allowlist:
            raise NairaError(
                PAYEE_NOT_ALLOWED,
                "payee is not on the signed allowlist",
                detail={"payee_id": payee.id, "rule_id": rule.id},
            )


def _weekly_cap(config: Config, rule: Rule) -> int:
    """The payer's signed cap, never above the platform ceiling."""

    return min(config.weekly_cap_usdc, rule.weekly_cap_usdc)


def _per_payout_cap(config: Config, rule: Rule) -> int:
    return min(config.max_payout_usdc, rule.per_payout_cap_usdc)


def require_active_rule(store: Store, payer: str, *, now: int | None = None) -> Rule:
    """A payout needs the payer's current, unexpired signed rule."""

    now = now_epoch() if now is None else int(now)
    rule = store.rules.latest(payer)
    if rule is None or (rule.expires_at is not None and rule.expires_at <= now):
        raise NairaError(
            RULES_REQUIRED,
            "Create and sign your payout rules first.",
            status=409,
        )
    return rule


def check_caps(
    store: Store,
    config: Config,
    payer: str,
    amount_in_usdc: int,
    rule: Rule,
    *,
    extra_weekly: int = 0,
) -> None:
    per_cap = _per_payout_cap(config, rule)
    if amount_in_usdc > per_cap:
        raise NairaError(
            OVER_CAP,
            "amount is above the per-payout cap",
            detail={
                "cap_type": "per_payout",
                "cap_usdc": per_cap,
                "amount_usdc": amount_in_usdc,
            },
        )

    weekly_cap = _weekly_cap(config, rule)
    spent = store.payouts.weekly_spend(payer, since_iso=iso_seconds_ago(WEEK_SECONDS))
    if spent + extra_weekly + amount_in_usdc > weekly_cap:
        raise NairaError(
            OVER_CAP,
            "amount is above the weekly cap",
            detail={
                "cap_type": "weekly",
                "cap_usdc": weekly_cap,
                "spent_usdc": spent,
                "amount_usdc": amount_in_usdc,
            },
        )


def approval_required(rule: Rule | None, amount_in_usdc: int) -> bool:
    return bool(
        rule
        and rule.approval_threshold_usdc > 0
        and amount_in_usdc > rule.approval_threshold_usdc
    )


def create_rule(
    store: Store,
    config: Config,
    *,
    payer: str,
    per_payout_cap_usdc: int | None = None,
    weekly_cap_usdc: int | None = None,
    min_rate_micro: int = 0,
    approval_threshold_usdc: int = 0,
    payee_allowlist: Sequence[str] = (),
    expires_at: int | None = None,
    signature: str | None = None,
    now: int | None = None,
) -> Rule:
    now = now_epoch() if now is None else int(now)
    if per_payout_cap_usdc is None or weekly_cap_usdc is None:
        raise NairaError(
            VALIDATION,
            "per_payout_cap_usdc and weekly_cap_usdc are required",
            detail={
                "fields": [
                    field
                    for field, value in (
                        ("per_payout_cap_usdc", per_payout_cap_usdc),
                        ("weekly_cap_usdc", weekly_cap_usdc),
                    )
                    if value is None
                ]
            },
        )
    per_cap = int(per_payout_cap_usdc)
    weekly_cap = int(weekly_cap_usdc)
    if per_cap <= 0 or weekly_cap <= 0:
        raise NairaError(VALIDATION, "caps must be greater than zero")
    if per_cap > weekly_cap:
        raise NairaError(
            VALIDATION,
            "per-payout cap cannot exceed the weekly cap",
            detail={"per_payout_cap_usdc": per_cap, "weekly_cap_usdc": weekly_cap},
        )
    # The platform limits are ceilings, not defaults. A rule may not exceed them.
    if per_cap > config.max_payout_usdc:
        raise NairaError(
            VALIDATION,
            "per-payout cap exceeds the platform ceiling",
            detail={
                "cap_type": "per_payout",
                "cap_usdc": per_cap,
                "platform_ceiling_usdc": config.max_payout_usdc,
            },
        )
    if weekly_cap > config.weekly_cap_usdc:
        raise NairaError(
            VALIDATION,
            "weekly cap exceeds the platform ceiling",
            detail={
                "cap_type": "weekly",
                "cap_usdc": weekly_cap,
                "platform_ceiling_usdc": config.weekly_cap_usdc,
            },
        )
    if approval_threshold_usdc < 0 or min_rate_micro < 0:
        raise NairaError(VALIDATION, "rate and approval threshold cannot be negative")
    if expires_at is not None and int(expires_at) <= now:
        raise NairaError(VALIDATION, "rule expiry must be in the future")

    allowlist = [str(item) for item in payee_allowlist]
    for payee_id in allowlist:
        if store.payees.get_for_payer(payee_id, payer) is None:
            raise NairaError(
                VALIDATION,
                "allowlist contains an unknown payee",
                detail={"payee_id": payee_id},
            )

    return store.rules.create(
        payer=payer,
        per_payout_cap_usdc=per_cap,
        weekly_cap_usdc=weekly_cap,
        min_rate_micro=int(min_rate_micro),
        approval_threshold_usdc=int(approval_threshold_usdc),
        payee_allowlist=allowlist,
        expires_at=int(expires_at) if expires_at is not None else None,
        signature=signature,
    )


def pause_rule(store: Store, payer: str) -> Rule:
    """Pause the payer's newest rule. Caps, version and signature are untouched."""

    rule = store.rules.latest_any(payer)
    if rule is None:
        raise NairaError(
            RULES_REQUIRED,
            "Create and sign your payout rules first.",
            status=409,
        )
    if not rule.active:
        raise NairaError(
            VALIDATION,
            "rule is already paused",
            status=409,
            detail={"rule_id": rule.id},
        )
    store.rules.deactivate(payer)
    updated = store.rules.get(rule.id)
    assert updated is not None
    return updated


def resume_rule(store: Store, payer: str, *, now: int | None = None) -> Rule:
    """Resume the payer's newest rule without creating a new version."""

    now = now_epoch() if now is None else int(now)
    rule = store.rules.latest_any(payer)
    if rule is None:
        raise NairaError(
            RULES_REQUIRED,
            "Create and sign your payout rules first.",
            status=409,
        )
    if rule.expires_at is not None and rule.expires_at <= now:
        raise NairaError(
            VALIDATION,
            "rule has expired; create and sign new rules",
            status=409,
            detail={"rule_id": rule.id, "expires_at": rule.expires_at},
        )
    if rule.active:
        raise NairaError(
            VALIDATION,
            "rule is already active",
            status=409,
            detail={"rule_id": rule.id},
        )
    updated = store.rules.set_active(rule.id, payer, True)
    assert updated is not None
    return updated


# -------------------------------------------------------------------- quotes
def quote_to_model(
    data: Mapping[str, Any],
    config: Config,
    *,
    payer: str,
    payee_id: str,
    amount_in_usdc: int,
    now: int,
) -> Quote:
    rate = _rate_micro(data)
    if rate <= 0:
        raise NairaError(
            RATE_UNAVAILABLE,
            "desk returned a non-positive rate",
            detail={"rate_micro": rate},
        )
    amount_out = _as_int(
        _first(
            data,
            ("amount_out_cngn", "amount_out", "cngn_out", "out_amount"),
            cngn_for_usdc(amount_in_usdc, rate),
        )
    )
    if amount_out <= 0:
        raise NairaError(DESK_INVENTORY, "desk quote would pay out zero cNGN")
    spread_bps = _as_int(
        _first(data, ("spread_bps", "spread"), config.spread_bps),
        config.spread_bps,
    )
    min_out = _as_int(
        _first(data, ("min_out_cngn", "min_out", "minimum_out"), min_out_for(amount_out, config.min_out_bps)),
        min_out_for(amount_out, config.min_out_bps),
    )
    fee = _as_int(
        _first(data, ("fee_usdc", "fee"), spread_fee_usdc(amount_in_usdc, spread_bps)),
        spread_fee_usdc(amount_in_usdc, spread_bps),
    )
    desk_wallet = str(_first(data, ("desk", "desk_wallet"), config.desk_wallet))
    rate_out = _as_int(
        _first(data, ("rate_out_micro", "rate_out"), rate), rate
    )
    return Quote(
        id=new_id("qt"),
        payer=payer,
        payee_id=payee_id,
        amount_in_usdc=int(amount_in_usdc),
        rate_micro=rate,
        amount_out_cngn=amount_out,
        min_out_cngn=min_out,
        fee_usdc=fee,
        spread_bps=spread_bps,
        expires_at=_expires_at(data, config, now),
        desk=desk_wallet,
        status=QuoteStatus.LIVE,
        created_at=utcnow_iso(),
        rate_out_micro=rate_out,
    )


def create_quote(
    *,
    store: Store,
    config: Config,
    desk: DeskPort,
    payer: str,
    payee_id: str,
    amount_in_usdc: int,
    now: int | None = None,
) -> Quote:
    now = now_epoch() if now is None else int(now)
    if amount_in_usdc <= 0:
        raise NairaError(VALIDATION, "amount_in_usdc must be positive")
    payee = get_payee(store, payer, payee_id)
    rule = require_active_rule(store, payer, now=now)
    check_payee_allowed(payee, rule)
    check_caps(store, config, payer, amount_in_usdc, rule)

    data = _desk_quote(desk, amount_in_usdc)
    quote = quote_to_model(
        data,
        config,
        payer=payer,
        payee_id=payee.id,
        amount_in_usdc=amount_in_usdc,
        now=now,
    )
    if rule is not None and rule.min_rate_micro and quote.rate_micro < rule.min_rate_micro:
        raise NairaError(
            RATE_TOO_LOW,
            "desk rate is below the payer's minimum",
            detail={
                "rate_micro": quote.rate_micro,
                "min_rate_micro": rule.min_rate_micro,
                "rule_id": rule.id,
            },
        )
    if quote.is_expired(now):
        raise NairaError(QUOTE_EXPIRED, "desk returned an already-expired quote")

    stored = store.quotes.create(quote)
    stored.rate_out_micro = quote.rate_out_micro
    store.metrics.incr("quotes.created")
    store.metrics.incr("quotes.amount_in_usdc", amount_in_usdc)
    return stored


def desk_quote(config: Config, desk: DeskPort, amount_in_usdc: int, *, now: int | None = None) -> Quote:
    now = now_epoch() if now is None else int(now)
    if amount_in_usdc <= 0:
        raise NairaError(VALIDATION, "amount_in_usdc must be positive")
    if amount_in_usdc > config.max_payout_usdc:
        raise NairaError(
            OVER_CAP,
            "amount is above the desk maximum",
            detail={
                "cap_type": "desk_max",
                "cap_usdc": config.max_payout_usdc,
                "amount_usdc": amount_in_usdc,
            },
        )
    data = _desk_quote(desk, amount_in_usdc)
    quote = quote_to_model(
        data,
        config,
        payer="",
        payee_id="",
        amount_in_usdc=amount_in_usdc,
        now=now,
    )
    return quote


# ------------------------------------------------------------------- payouts
@dataclass(slots=True)
class PayoutResult:
    payout: Payout
    unsigned_tx: str | None = None
    receipt: Receipt | None = None


def _get_quote_for_fill(
    store: Store,
    payer: str,
    quote_id: str,
    *,
    now: int,
) -> Quote:
    quote = store.quotes.get_for_payer(quote_id, payer)
    if quote is None:
        raise NairaError(NOT_FOUND, "quote not found", detail={"quote_id": quote_id})
    if quote.status == QuoteStatus.USED:
        raise NairaError(VALIDATION, "quote has already been used")
    if quote.status == QuoteStatus.EXPIRED or quote.is_expired(now):
        if quote.status != QuoteStatus.EXPIRED:
            store.quotes.set_status(quote.id, QuoteStatus.EXPIRED)
        raise NairaError(
            QUOTE_EXPIRED,
            "quote has expired; request a new quote",
            detail={"quote_id": quote.id, "expires_at": quote.expires_at},
        )
    return quote


@dataclass(slots=True)
class BuiltTx:
    unsigned_tx: str
    memo: str | None = None
    memo_hash: str | None = None


def _build_unsigned(
    *,
    desk: DeskPort,
    payer: str,
    payee: Payee,
    quote: Quote,
) -> BuiltTx:
    data = _desk_build(desk, payer, payee.wallet, quote)
    unsigned_tx = _first(data, ("tx_base64", "unsigned_tx", "tx", "transaction"))
    if not unsigned_tx:
        raise NairaError(CHAIN_ERROR, "desk did not return an unsigned transaction")

    memo = _first(data, ("memo", "receipt_memo"), "")
    if isinstance(memo, Mapping):
        memo = json.dumps(memo, sort_keys=True, separators=(",", ":"))
    memo = str(memo)
    memo_digest = str(
        _first(data, ("memo_hash", "memoHash"), hash_memo(memo) if memo else "")
    )
    return BuiltTx(
        unsigned_tx=str(unsigned_tx),
        memo=memo or None,
        memo_hash=memo_digest or None,
    )


def _create_built_payout(
    store: Store,
    *,
    payer: str,
    payee: Payee,
    quote: Quote,
    unsigned_tx: str,
    memo: str | None,
    memo_digest: str | None,
    batch_id: str | None = None,
) -> Payout:
    created = store.payouts.create(
        Payout(
            id=new_id("po"),
            quote_id=quote.id,
            payer=payer,
            payee_id=payee.id,
            amount_in_usdc=quote.amount_in_usdc,
            amount_out_cngn=quote.amount_out_cngn,
            status=PayoutStatus.QUOTED,
            batch_id=batch_id,
        )
    )
    store.metrics.incr("payouts.created")
    built = store.payouts.transition(
        created.id,
        PayoutStatus.BUILT,
        unsigned_tx=unsigned_tx,
        memo=memo,
        memo_hash=memo_digest,
    )
    store.metrics.incr("payouts.built")
    store.quotes.set_status(quote.id, QuoteStatus.USED)
    return built


def create_payout(
    *,
    store: Store,
    config: Config,
    desk: DeskPort,
    chain: ChainPort,
    payer: str,
    quote_id: str,
    auto_submit: bool = False,
    now: int | None = None,
) -> PayoutResult:
    now = now_epoch() if now is None else int(now)
    if auto_submit and not (config.allow_dev_auth and config.cluster == "devnet"):
        raise NairaError(
            DEV_AUTH_DISABLED,
            "auto_submit requires local dev auth",
            status=403,
            detail={
                "allow_dev_auth": bool(config.allow_dev_auth),
                "cluster": config.cluster,
            },
        )

    quote = _get_quote_for_fill(store, payer, quote_id, now=now)
    payee = get_payee(store, payer, quote.payee_id)
    rule = require_active_rule(store, payer, now=now)
    check_payee_allowed(payee, rule)
    check_caps(store, config, payer, quote.amount_in_usdc, rule)

    if approval_required(rule, quote.amount_in_usdc):
        # Approval threshold: hold; no money moves and no transaction is built.
        held = store.payouts.create(
            Payout(
                id=new_id("po"),
                quote_id=quote.id,
                payer=payer,
                payee_id=payee.id,
                amount_in_usdc=quote.amount_in_usdc,
                amount_out_cngn=quote.amount_out_cngn,
                status=PayoutStatus.HELD,
                error_code="APPROVAL_REQUIRED",
            )
        )
        store.quotes.set_status(quote.id, QuoteStatus.USED)
        store.metrics.incr("payouts.created")
        store.metrics.incr("payouts.held")
        return PayoutResult(payout=held)

    built_tx = _build_unsigned(desk=desk, payer=payer, payee=payee, quote=quote)
    payout = _create_built_payout(
        store,
        payer=payer,
        payee=payee,
        quote=quote,
        unsigned_tx=built_tx.unsigned_tx,
        memo=built_tx.memo,
        memo_digest=built_tx.memo_hash,
    )

    if not auto_submit:
        return PayoutResult(payout=payout, unsigned_tx=built_tx.unsigned_tx)
    try:
        result = _mapping(chain.submit_fill(built_tx.unsigned_tx, sign_payer=True))
    except NairaError as exc:
        _mark_submit_error(store, payout, exc)
        raise

    receipt = settle(
        store=store,
        config=config,
        payout=payout,
        quote=quote,
        payee=payee,
        result=result,
        now=now,
    )
    settled = store.payouts.get(payout.id)
    assert settled is not None
    return PayoutResult(
        payout=settled, unsigned_tx=built_tx.unsigned_tx, receipt=receipt
    )


def submit_payout(
    *,
    store: Store,
    config: Config,
    desk: DeskPort,
    payer: str,
    payout_id: str,
    signed_tx: str,
    now: int | None = None,
) -> PayoutResult:
    now = now_epoch() if now is None else int(now)
    payout = store.payouts.get_for_payer(payout_id, payer)
    if payout is None:
        raise NairaError(NOT_FOUND, "payout not found", detail={"payout_id": payout_id})

    if payout.status == PayoutStatus.SETTLED:
        receipt = store.receipts.get_by_payout(payout.id)
        # Idempotent: the caller may be retrying after a lost response.
        return PayoutResult(payout=payout, receipt=receipt)
    if payout.status in (PayoutStatus.SUBMITTED, PayoutStatus.UNKNOWN):
        raise NairaError(
            UNKNOWN_OUTCOME,
            "payout outcome is unknown; it will not be retried automatically",
            detail={"payout_id": payout.id, "status": payout.status.value},
        )
    if payout.status not in (PayoutStatus.BUILT, PayoutStatus.SIGNED):
        raise NairaError(
            VALIDATION,
            f"payout is not ready to submit (status {payout.status.value})",
            detail={"payout_id": payout.id, "status": payout.status.value},
        )
    if not signed_tx.strip():
        raise NairaError(VALIDATION, "signed_tx is required")

    quote = store.quotes.get(payout.quote_id)
    if quote is None:
        raise NairaError(NOT_FOUND, "quote not found", detail={"quote_id": payout.quote_id})
    payee = get_payee(store, payer, payout.payee_id)

    try:
        result = _mapping(desk.submit(signed_tx))
    except NairaError as exc:
        logger.warning(
            "payout submit failed payout=%s code=%s message=%s detail=%s",
            payout.id,
            exc.code,
            exc.message,
            exc.detail,
        )
        _mark_submit_error(store, payout, exc)
        raise

    receipt = settle(
        store=store,
        config=config,
        payout=payout,
        quote=quote,
        payee=payee,
        result=result,
        now=now,
    )
    settled = store.payouts.get(payout.id)
    assert settled is not None
    return PayoutResult(payout=settled, receipt=receipt)


def _mark_submit_error(store: Store, payout: Payout, exc: NairaError) -> None:
    try:
        if exc.code == UNKNOWN_OUTCOME:
            store.payouts.transition(
                payout.id, PayoutStatus.UNKNOWN, error_code=UNKNOWN_OUTCOME
            )
            store.metrics.incr("payouts.unknown")
        else:
            store.payouts.transition(payout.id, PayoutStatus.FAILED, error_code=exc.code)
            store.metrics.incr("payouts.failed")
    except (ValueError, KeyError):
        # The row may already have moved (e.g. a race); the HTTP error is still
        # the correct answer.
        pass


def _default_legs(config: Config, payout: Payout, payee: Payee) -> list[dict[str, Any]]:
    return [
        {
            "asset": "USDC",
            "mint": config.usdc_mint,
            "decimals": 6,
            "from": payout.payer,
            "to": config.desk_wallet,
            "source": payout.payer,
            "destination": config.desk_wallet,
            "amount": payout.amount_in_usdc,
        },
        {
            "asset": "cNGN",
            "mint": config.cngn_mint,
            "decimals": 6,
            "from": config.desk_wallet,
            "to": payee.wallet,
            "source": config.desk_wallet,
            "destination": payee.wallet,
            "amount": payout.amount_out_cngn,
        },
    ]


def settle(
    *,
    store: Store,
    config: Config,
    payout: Payout,
    quote: Quote,
    payee: Payee,
    result: Mapping[str, Any],
    now: int | None = None,
) -> Receipt:
    result = dict(result)
    _payload_error(result, "chain rejected the transaction")

    txid = _first(result, ("txid", "signature", "tx_hash", "transaction_id"))
    if not txid:
        unknown = bool(
            result.get("unknown")
            or result.get("timeout")
            or str(result.get("status", "")).lower() == "unknown"
        )
        if unknown:
            try:
                store.payouts.transition(
                    payout.id, PayoutStatus.UNKNOWN, error_code=UNKNOWN_OUTCOME
                )
                store.metrics.incr("payouts.unknown")
            except ValueError:
                pass
            raise NairaError(
                UNKNOWN_OUTCOME,
                "payout outcome is unknown; do not retry blindly",
                detail={"payout_id": payout.id},
            )
        try:
            store.payouts.transition(
                payout.id, PayoutStatus.FAILED, error_code=CHAIN_ERROR
            )
            store.metrics.incr("payouts.failed")
        except ValueError:
            pass
        raise NairaError(
            CHAIN_ERROR,
            "chain did not return a transaction id",
            detail={"payout_id": payout.id},
        )

    if payout.status == PayoutStatus.BUILT:
        store.payouts.transition(
            payout.id, PayoutStatus.SUBMITTED, txid=str(txid)
        )
    elif payout.status == PayoutStatus.SIGNED:
        store.payouts.transition(
            payout.id, PayoutStatus.SUBMITTED, txid=str(txid)
        )

    receipt_id = new_id("rc")
    memo = _first(result, ("memo",), None)
    if not memo:
        memo = payout.memo or receipt_memo(
            receipt_id=receipt_id,
            payout_id=payout.id,
            payer=payout.payer,
            recipient=payee.wallet,
            usdc=payout.amount_in_usdc,
            cngn=payout.amount_out_cngn,
            rate_micro=quote.rate_micro,
            nonce=quote.id,
            created_at=utcnow_iso(),
            desk=quote.desk,
        )
    if isinstance(memo, Mapping):
        memo = json.dumps(memo, sort_keys=True, separators=(",", ":"))
    memo = str(memo)

    digest = _first(result, ("memo_hash", "memoHash"), None)
    if not digest:
        digest = payout.memo_hash or hash_memo(memo)
    digest = str(digest)

    legs = _first(result, ("legs", "transfers"), None)
    if not isinstance(legs, list) or not legs:
        legs = _default_legs(config, payout, payee)
    legs = [dict(leg) if isinstance(leg, Mapping) else {"value": leg} for leg in legs]

    slot = _as_int(_first(result, ("slot", "slot_height"), 0))
    verified = bool(result.get("verified", True)) and not bool(result.get("mismatch"))

    receipt = Receipt(
        id=receipt_id,
        payout_id=payout.id,
        txid=str(txid),
        memo_hash=digest,
        memo=memo,
        legs=legs,
        slot=slot,
        verified=verified,
        created_at=utcnow_iso(),
    )
    store.receipts.create(receipt)
    settled = store.payouts.transition(
        payout.id,
        PayoutStatus.SETTLED,
        receipt_id=receipt.id,
        txid=str(txid),
        error_code=None,
    )
    store.metrics.incr("payouts.settled")
    store.metrics.incr("volume_in_usdc", settled.amount_in_usdc)
    store.metrics.incr("volume_out_cngn", settled.amount_out_cngn)
    return receipt


# --------------------------------------------------------------------- batch
def create_batch(
    *,
    store: Store,
    config: Config,
    desk: DeskPort,
    payer: str,
    quote_ids: Sequence[str],
    now: int | None = None,
) -> tuple[str, list[PayoutResult]]:
    now = now_epoch() if now is None else int(now)
    if not quote_ids:
        raise NairaError(VALIDATION, "quote_ids cannot be empty")
    if len(set(quote_ids)) != len(quote_ids):
        raise NairaError(VALIDATION, "quote_ids contains duplicates")

    rule = require_active_rule(store, payer, now=now)
    quotes: list[tuple[Quote, Payee]] = []
    total = 0
    for quote_id in quote_ids:
        quote = _get_quote_for_fill(store, payer, quote_id, now=now)
        payee = get_payee(store, payer, quote.payee_id)
        check_payee_allowed(payee, rule)
        check_caps(store, config, payer, quote.amount_in_usdc, rule)
        total += quote.amount_in_usdc
        quotes.append((quote, payee))

    # The batch as a whole must also fit the weekly cap.
    weekly_cap = _weekly_cap(config, rule)
    spent = store.payouts.weekly_spend(payer, since_iso=iso_seconds_ago(WEEK_SECONDS))
    if spent + total > weekly_cap:
        raise NairaError(
            OVER_CAP,
            "batch is above the weekly cap",
            detail={
                "cap_type": "weekly",
                "cap_usdc": weekly_cap,
                "spent_usdc": spent,
                "batch_usdc": total,
            },
        )

    batch_id = store.batches.create(payer=payer)
    results: list[PayoutResult] = []
    for quote, payee in quotes:
        if approval_required(rule, quote.amount_in_usdc):
            held = store.payouts.create(
                Payout(
                    id=new_id("po"),
                    quote_id=quote.id,
                    payer=payer,
                    payee_id=payee.id,
                    amount_in_usdc=quote.amount_in_usdc,
                    amount_out_cngn=quote.amount_out_cngn,
                    status=PayoutStatus.HELD,
                    error_code="APPROVAL_REQUIRED",
                    batch_id=batch_id,
                )
            )
            store.quotes.set_status(quote.id, QuoteStatus.USED)
            store.metrics.incr("payouts.created")
            store.metrics.incr("payouts.held")
            results.append(PayoutResult(payout=held))
            continue

        provisional = _build_unsigned(
            desk=desk, payer=payer, payee=payee, quote=quote
        )
        built = _create_built_payout(
            store,
            payer=payer,
            payee=payee,
            quote=quote,
            unsigned_tx=provisional.unsigned_tx,
            memo=provisional.memo,
            memo_digest=provisional.memo_hash,
            batch_id=batch_id,
        )
        results.append(
            PayoutResult(payout=built, unsigned_tx=provisional.unsigned_tx)
        )

    store.metrics.incr("payouts.batches", 1)
    return batch_id, results


# ---------------------------------------------------------------------- desk
def get_desk_state(config: Config, desk: DeskPort) -> DeskState:
    data = _mapping(desk.state())
    _payload_error(data, "desk state is unavailable")
    rate = _rate_micro(data)
    if rate <= 0:
        raise NairaError(
            RATE_UNAVAILABLE,
            "desk has no fresh rate",
            detail={"source": "desk"},
        )
    return DeskState(
        usdc=_as_int(_first(data, ("usdc", "usdc_balance", "inventory_usdc"), 0)),
        cngn=_as_int(_first(data, ("cngn", "cngn_balance", "inventory_cngn"), 0)),
        rate_micro=rate,
        spread_bps=_as_int(_first(data, ("spread_bps", "spread"), config.spread_bps), config.spread_bps),
        max_usdc=_as_int(
            _first(data, ("max_usdc", "max_usdc_amount", "limit_usdc"), config.max_payout_usdc),
            config.max_payout_usdc,
        ),
        paused=bool(data.get("paused", False)),
        updated_at=str(_first(data, ("updated_at", "at"), utcnow_iso())),
    )


def get_live_rate(
    config: Config,
    desk: DeskPort,
    *,
    now: int | None = None,
) -> dict[str, Any]:
    """Public live rate with provenance. Never substitutes the fixed fallback."""

    now = now_epoch() if now is None else int(now)
    try:
        data = _mapping(desk.state())
        _payload_error(data, "desk rate is unavailable")
    except NairaError as exc:
        if exc.code == RATE_UNAVAILABLE:
            raise
        raise NairaError(
            RATE_UNAVAILABLE,
            "live rate is unavailable",
            detail={"reason": exc.code},
        ) from None

    rate = _rate_micro(data)
    if rate <= 0:
        raise NairaError(
            RATE_UNAVAILABLE,
            "live rate is unavailable",
            detail={"reason": "no_rate"},
        )

    nested_raw = data.get("rate")
    nested: Mapping[str, Any] = nested_raw if isinstance(nested_raw, Mapping) else {}

    source = str(
        _first(data, ("rate_source", "source"), _first(nested, ("source",), "desk"))
    )
    at_raw = _first(data, ("rate_at", "at"), _first(nested, ("at",), None))
    at = _as_int(at_raw) if at_raw not in (None, "") else None
    stale = bool(
        _first(data, ("rate_stale", "stale"), _first(nested, ("stale",), False))
    )
    spread_bps = _as_int(
        _first(data, ("spread_bps", "spread"), config.spread_bps),
        config.spread_bps,
    )
    rate_out = _as_int(
        _first(data, ("rate_out_micro", "rate_out"), 0), 0
    )
    if rate_out <= 0:
        rate_out = rate * (10_000 - spread_bps) // 10_000
    expires_raw = _first(
        data,
        ("rate_expires_at", "rate_expires", "expires_at"),
        _first(nested, ("expires_at",), None),
    )
    expires_at = (
        _as_int(expires_raw) if expires_raw not in (None, "") else None
    )
    if expires_at is None and at is not None:
        expires_at = at + int(config.rate_ttl_s)

    if stale:
        raise NairaError(
            RATE_UNAVAILABLE,
            "live rate is stale",
            detail={"source": source},
        )
    if at is not None and now - at > int(config.rate_max_stale_s):
        raise NairaError(
            RATE_UNAVAILABLE,
            "live rate is older than the maximum age",
            detail={
                "source": source,
                "age_s": now - at,
                "max_stale_s": int(config.rate_max_stale_s),
            },
        )
    if expires_at is not None and expires_at <= now:
        raise NairaError(
            RATE_UNAVAILABLE,
            "live rate has expired",
            detail={"source": source, "expires_at": expires_at},
        )

    return {
        "ok": True,
        "rate_micro": rate,
        "rate_out_micro": rate_out,
        "source": source,
        "at": at,
        "stale": False,
        "spread_bps": spread_bps,
        "expires_at": expires_at,
        "desk": str(_first(data, ("desk", "desk_wallet"), config.desk_wallet)),
    }


def get_balances(desk: DeskPort, wallet: str) -> dict[str, int]:
    data = _mapping(desk.balances(wallet))
    _payload_error(data, "balances are unavailable")
    return {
        "usdc": _as_int(_first(data, ("usdc", "usdc_balance"), 0)),
        "cngn": _as_int(_first(data, ("cngn", "cngn_balance"), 0)),
    }


def build_desk_fill(
    *,
    config: Config,
    desk: DeskPort,
    chain: ChainPort,
    payer: str,
    recipient: str,
    usdc: int,
    cngn: int,
    nonce: int | str | None,
) -> str:
    if usdc <= 0 or cngn <= 0:
        raise NairaError(VALIDATION, "usdc and cngn must be positive")
    if usdc > config.max_payout_usdc:
        raise NairaError(
            OVER_CAP,
            "amount is above the desk maximum",
            detail={"cap_type": "desk_max", "cap_usdc": config.max_payout_usdc},
        )
    # The fill carries the desk's live rate in its memo; never a constant here.
    desk_rate_micro = get_desk_state(config, desk).rate_micro
    if desk_rate_micro <= 0:
        raise NairaError(RATE_UNAVAILABLE, "desk has no live rate for the fill")
    nonce_value: int | str = nonce if nonce not in (None, "") else int(now_epoch() * 1000)
    data = _mapping(
        chain.build_fill(
            payer=payer,
            desk=config.desk_wallet,
            recipient=recipient,
            usdc=usdc,
            cngn=cngn,
            rate_micro=desk_rate_micro,
            nonce=nonce_value,
        )
    )
    _payload_error(data, "chain could not build the fill")
    tx = _first(data, ("tx_base64", "unsigned_tx", "tx", "transaction"))
    if not tx:
        raise NairaError(CHAIN_ERROR, "chain did not return an unsigned transaction")
    return str(tx)


# ------------------------------------------------------------------- metrics
def metrics_snapshot(store: Store) -> dict[str, Any]:
    counters = store.metrics.all()
    settled = store.payouts.count(PayoutStatus.SETTLED.value)
    failed = store.payouts.count(PayoutStatus.FAILED.value)
    held = store.payouts.count(PayoutStatus.HELD.value)
    unknown = store.payouts.count(PayoutStatus.UNKNOWN.value)
    usdc, cngn = store.payouts.sum_settled()
    return {
        "ok": True,
        "counters": counters,
        "payments": settled,
        "failures": failed,
        "held": held,
        "unknown": unknown,
        "volume_in_usdc": usdc,
        "volume_out_cngn": cngn,
    }


# --------------------------------------------------------------------- util
def _format_units(value: int) -> str:
    whole, fraction = divmod(int(value), 1_000_000)
    if not fraction:
        return str(whole)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def rule_to_signed_text(rule: Rule, config: Config) -> str:
    """The text the payer signs for a rule version (used by B5's consent sheet)."""

    return "\n".join(
        [
            "NairaRail: payout rules",
            f"Account: {rule.payer}",
            f"Payees: {len(rule.payee_allowlist)} allowed",
            f"Per payout: {_format_units(rule.per_payout_cap_usdc)} USDC",
            f"Per week: {_format_units(rule.weekly_cap_usdc)} USDC",
            f"Minimum rate: {_format_units(rule.min_rate_micro)} NGN/USD",
            f"Ask me above: {_format_units(rule.approval_threshold_usdc)} USDC",
            f"Rule id: {rule.id}",
        ]
    )


__all__ = [
    "PayoutResult",
    "approval_required",
    "build_desk_fill",
    "check_caps",
    "check_payee_allowed",
    "create_batch",
    "create_payout",
    "create_quote",
    "create_rule",
    "desk_quote",
    "get_balances",
    "get_desk_state",
    "get_live_rate",
    "get_payee",
    "metrics_snapshot",
    "pause_rule",
    "quote_to_model",
    "require_active_rule",
    "resume_rule",
    "rule_to_signed_text",
    "settle",
    "submit_payout",
]
