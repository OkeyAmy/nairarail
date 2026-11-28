"""The agent's closed tool set.

The model sees exactly two decision functions, ``pay_vault`` and ``hold``, both
with a ``{"reason": string}`` schema (see :data:`DECISION_TOOL_SPECS`). The
seven handlers below remain available for direct/operator/test use via
:func:`execute`; only ``pay_vault`` and ``hold`` are sent to the model:

=============  ==========================================================
``get_rate``   live ``/v1/rate`` when reachable, else the desk's own rate
``get_rule``   the payer's latest signed rule (must exist)
``list_payees`` the payer's saved payees
``quote``      a firm desk quote for one payee and amount
``pay_vault``  quote -> policy -> ``DeskService.build(mode="vault")`` -> submit
``hold``       record a reason; no payment, no transaction
``receipt``    look up a stored receipt by receipt id, payout id or txid
=============  ==========================================================

``pay_vault`` takes no destination argument. The recipient is always the stored
payee wallet, and the transaction is built by the desk in vault mode: the agent
key signs server-side, the payer does not sign and the agent holds no raw key.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from ..core.models import (
    Payout,
    PayoutStatus,
    Receipt,
    new_id,
)
from ..core.timeutil import iso_seconds_ago, utcnow_iso
from ..desk.service import DeskError
from . import policy

MICRO = 1_000_000
WEEK_SECONDS = 7 * 86_400

CODE_TOOL_NOT_ALLOWED = "TOOL_NOT_ALLOWED"
CODE_TOOL_INVALID_ARGUMENT = "TOOL_INVALID_ARGUMENT"
CODE_TOOL_MISSING_ARGUMENT = "TOOL_MISSING_ARGUMENT"
CODE_PAYEE_REQUIRED = "PAYEE_REQUIRED"
CODE_PAYEE_MISMATCH = "PAYEE_MISMATCH"
CODE_AMOUNT_REQUIRED = "AMOUNT_REQUIRED"
CODE_AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
CODE_AMOUNT_INVALID = "AMOUNT_INVALID"
CODE_VAULT_UNSUPPORTED = "VAULT_UNSUPPORTED"
CODE_STORE_UNAVAILABLE = "STORE_UNAVAILABLE"
CODE_UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
CODE_RECEIPT_NOT_FOUND = "RECEIPT_NOT_FOUND"
CODE_MODEL_HOLD = "MODEL_HOLD"

TOOL_GET_RATE = "get_rate"
TOOL_GET_RULE = "get_rule"
TOOL_LIST_PAYEES = "list_payees"
TOOL_QUOTE = "quote"
TOOL_PAY_VAULT = "pay_vault"
TOOL_HOLD = "hold"
TOOL_RECEIPT = "receipt"

TOOL_NAMES = frozenset(
    {
        TOOL_GET_RATE,
        TOOL_GET_RULE,
        TOOL_LIST_PAYEES,
        TOOL_QUOTE,
        TOOL_PAY_VAULT,
        TOOL_HOLD,
        TOOL_RECEIPT,
    }
)

# The model only ever sees these two actions. Everything else is context in the
# prompt; the model cannot ask the agent to look things up. Both tools take a
# single reason string because the payee and amount are pinned by the run.
DECISION_TOOL_NAMES = frozenset({TOOL_PAY_VAULT, TOOL_HOLD})

_DECISION_PARAMETERS = {
    "type": "object",
    "properties": {"reason": {"type": "string"}},
    "required": ["reason"],
}

DECISION_TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": TOOL_PAY_VAULT,
            "description": (
                "Pay the payee and amount from the facts using the mandate "
                "vault. Use only when every rule check passes."
            ),
            "parameters": _DECISION_PARAMETERS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_HOLD,
            "description": (
                "Do not pay. Hold with a short reason when anything is missing, "
                "unsafe, over a cap, below the rate floor or above the approval "
                "threshold."
            ),
            "parameters": _DECISION_PARAMETERS,
        },
    },
)

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": TOOL_GET_RATE,
            "description": "Read the current USDC->NGN rate with provenance.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_GET_RULE,
            "description": (
                "Read the payer's latest signed payout rule: caps, minimum rate, "
                "approval threshold, allowlist and expiry."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_LIST_PAYEES,
            "description": "List the payer's saved payees and whether each is allowlisted.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_QUOTE,
            "description": (
                "Get a firm desk quote for paying one saved payee. Read-only; "
                "does not move money."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "payee_id": {
                        "type": "string",
                        "description": "The saved payee id from list_payees.",
                    },
                    "amount_usdc": {
                        "type": "string",
                        "description": "Amount in USDC as a decimal string, e.g. \"0.1\".",
                    },
                },
                "required": ["payee_id", "amount_usdc"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_PAY_VAULT,
            "description": (
                "Pay one saved, allowlisted payee from the mandate vault. Builds "
                "and submits a vault-mode fill with no payer signature. The "
                "recipient is always the stored payee wallet."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "payee_id": {
                        "type": "string",
                        "description": "The saved payee id. It must already be allowlisted.",
                    },
                    "amount_usdc": {
                        "type": "string",
                        "description": "Amount in USDC as a decimal string, e.g. \"0.1\".",
                    },
                },
                "required": ["payee_id", "amount_usdc"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_HOLD,
            "description": (
                "Do not pay. Record a short reason code and optional detail for "
                "the payer. Use this when anything is missing, unsafe, above a "
                "cap, below the minimum rate, or above the approval threshold."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Short reason code, e.g. RATE_TOO_LOW.",
                    },
                    "detail": {
                        "type": "string",
                        "description": "Optional one-line explanation.",
                    },
                },
                "required": ["reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_RECEIPT,
            "description": "Look up a stored receipt by receipt id, payout id or txid.",
            "parameters": {
                "type": "object",
                "properties": {
                    "receipt_id": {"type": "string"},
                    "payout_id": {"type": "string"},
                    "txid": {"type": "string"},
                },
            },
        },
    },
)

_TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    TOOL_GET_RATE: frozenset(),
    TOOL_GET_RULE: frozenset(),
    TOOL_LIST_PAYEES: frozenset(),
    TOOL_QUOTE: frozenset({"payee_id", "amount_usdc"}),
    TOOL_PAY_VAULT: frozenset({"payee_id", "amount_usdc"}),
    TOOL_HOLD: frozenset({"reason", "detail"}),
    TOOL_RECEIPT: frozenset({"receipt_id", "payout_id", "txid"}),
}


class ToolError(Exception):
    """A typed refusal from a tool. The loop turns it into a held decision."""

    def __init__(self, code: str, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        if self.detail is not None:
            out["detail"] = self.detail
        return out

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ToolError(code={self.code!r}, message={self.message!r})"


@dataclass
class ToolContext:
    """Everything a tool may touch. No wallet, no signer, no chain client."""

    payer: str
    store: Any
    desk: Any
    config: Any
    payee_id: str | None = None
    amount_in_usdc: int | None = None
    rate_provider: Callable[[], Mapping[str, Any]] | None = None
    vault: Mapping[str, Any] | None = None
    now: int = 0
    model: str = ""
    paid_this_run: bool = False
    notes: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        self.notes.append(message)


@dataclass(frozen=True)
class ToolResult:
    name: str
    ok: bool
    action: str
    code: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    quote: Mapping[str, Any] | None = None
    txid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "tool": self.name,
            "ok": self.ok,
            "action": self.action,
            "code": self.code,
            "message": self.message,
            "data": dict(self.data),
        }
        if self.quote is not None:
            out["quote"] = _compact_quote(self.quote)
        if self.txid:
            out["txid"] = self.txid
        return out


# ------------------------------------------------------------------- parsing
def parse_amount_usdc(value: Any) -> int:
    """Parse a human USDC amount (``"0.1"`` or ``1``) into base units.

    Rejects floats, booleans, negatives, zero and more than six decimals. An
    integer is read as whole USDC (not base units) because the tool argument is
    named ``amount_usdc``.
    """
    if isinstance(value, bool):
        raise ToolError(CODE_AMOUNT_INVALID, "amount must not be a boolean")
    if isinstance(value, int):
        decimal_value = Decimal(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ToolError(CODE_AMOUNT_INVALID, "amount is empty")
        try:
            decimal_value = Decimal(text)
        except InvalidOperation as exc:
            raise ToolError(CODE_AMOUNT_INVALID, f"not a decimal amount: {value!r}") from exc
    elif isinstance(value, float):
        raise ToolError(CODE_AMOUNT_INVALID, "amount must not be a float")
    else:
        raise ToolError(CODE_AMOUNT_INVALID, "amount must be a decimal string")

    if decimal_value <= 0:
        raise ToolError(CODE_AMOUNT_INVALID, "amount must be greater than zero")
    scaled = decimal_value * MICRO
    if scaled != scaled.to_integral_value():
        raise ToolError(CODE_AMOUNT_INVALID, "amount has more than six decimals")
    amount = int(scaled)
    if amount <= 0:
        raise ToolError(CODE_AMOUNT_INVALID, "amount rounds to zero base units")
    return amount


def format_amount_usdc(amount: int) -> str:
    whole, fraction = divmod(int(amount), MICRO)
    if not fraction:
        return str(whole)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def _compact_quote(quote: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "quote_id",
        "amount_in_usdc",
        "rate_micro",
        "rate_out_micro",
        "amount_out_cngn",
        "min_out_cngn",
        "spread_bps",
        "fee_usdc",
        "expires_at_epoch",
        "quote_expires_at",
        "desk",
        "source",
        "at",
    )
    return {key: quote.get(key) for key in keys if quote.get(key) is not None}


# --------------------------------------------------------------- rate source
def desk_rate(desk: Any) -> dict[str, Any]:
    """The desk's own current rate. Raises ``RATE_UNAVAILABLE`` if it has none."""
    try:
        state = desk.state() or {}
    except DeskError as exc:
        raise ToolError(exc.code, exc.message, exc.detail) from exc
    rate = int(state.get("rate_micro") or 0)
    if rate <= 0:
        raise ToolError(
            policy.REASON_RATE_UNAVAILABLE,
            "desk has no fresh rate",
            {"desk": state.get("desk"), "paused": state.get("paused")},
        )
    return {
        "ok": True,
        "rate_micro": rate,
        "rate_out_micro": int(state.get("rate_out_micro") or 0) or None,
        "source": state.get("rate_source") or state.get("source") or "desk",
        "at": state.get("rate_at"),
        "expires_at": state.get("rate_expires_at"),
        "stale": state.get("rate_stale"),
        "spread_bps": state.get("spread_bps"),
        "desk": state.get("desk"),
    }


def make_rate_provider(desk: Any, api_url: str | None = None) -> Callable[[], dict[str, Any]]:
    """Live ``/v1/rate`` first, desk state second. Never invents a rate."""
    import httpx

    base = (api_url or "").rstrip("/")

    def provider() -> dict[str, Any]:
        if base:
            try:
                response = httpx.get(f"{base}/v1/rate", timeout=3.0)
                if response.status_code < 400:
                    body = response.json()
                    if isinstance(body, dict) and body.get("ok") is not False:
                        rate = int(body.get("rate_micro") or 0)
                        if rate > 0:
                            return {
                                "ok": True,
                                "rate_micro": rate,
                                "rate_out_micro": body.get("rate_out_micro"),
                                "source": body.get("source") or "api",
                                "at": body.get("at"),
                                "expires_at": body.get("expires_at"),
                                "stale": body.get("stale"),
                                "spread_bps": body.get("spread_bps"),
                                "desk": body.get("desk"),
                            }
            except (httpx.HTTPError, ValueError, TypeError):
                pass
        return desk_rate(desk)

    return provider


# ----------------------------------------------------------------- weekly
def _weekly_spend(ctx: ToolContext) -> int:
    try:
        return int(
            ctx.store.payouts.weekly_spend(
                ctx.payer, since_iso=iso_seconds_ago(WEEK_SECONDS)
            )
        )
    except Exception as exc:  # noqa: BLE001 - fail closed
        raise ToolError(
            CODE_STORE_UNAVAILABLE,
            "cannot read the payer's weekly spend; refusing to pay",
            {"error": type(exc).__name__},
        ) from exc


def _unknown_for(ctx: ToolContext, payee_id: str, amount: int) -> bool:
    """A prior unknown payout for this exact payee and amount blocks a retry."""
    try:
        payouts = ctx.store.payouts.list(ctx.payer, status="unknown", limit=200)
    except Exception:  # noqa: BLE001 - a read failure must not open the gate
        return True
    return policy.has_unresolved_unknown(
        payouts, payee_id=payee_id, amount_in_usdc=amount
    )


# ------------------------------------------------------------------ helpers
def _resolve_payee(ctx: ToolContext, arguments: Mapping[str, Any]) -> Any:
    requested = arguments.get("payee_id")
    if requested is None or (isinstance(requested, str) and not requested.strip()):
        requested = ctx.payee_id
    if not requested:
        raise ToolError(CODE_PAYEE_REQUIRED, "a payee_id is required")
    requested = str(requested).strip()
    if ctx.payee_id and requested != ctx.payee_id:
        raise ToolError(
            CODE_PAYEE_MISMATCH,
            "the model may not switch to a different payee for this run",
            {"expected": ctx.payee_id, "got": requested},
        )
    try:
        payee = ctx.store.payees.get_for_payer(requested, ctx.payer)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE,
            "cannot read payees",
            {"error": type(exc).__name__},
        ) from exc
    if payee is None:
        raise ToolError(
            policy.REASON_PAYEE_MISSING,
            "payee not found for this payer",
            {"payee_id": requested},
        )
    return payee


def _resolve_amount(ctx: ToolContext, arguments: Mapping[str, Any]) -> int:
    if "amount_usdc" in arguments:
        amount = parse_amount_usdc(arguments.get("amount_usdc"))
        if ctx.amount_in_usdc is not None and amount != ctx.amount_in_usdc:
            raise ToolError(
                CODE_AMOUNT_MISMATCH,
                "the model may not change the amount for this run",
                {
                    "expected": ctx.amount_in_usdc,
                    "got": amount,
                },
            )
        return amount
    if ctx.amount_in_usdc is not None:
        return int(ctx.amount_in_usdc)
    raise ToolError(CODE_AMOUNT_REQUIRED, "an amount_usdc is required")


def _record_ledger(
    ctx: ToolContext,
    *,
    quote: Mapping[str, Any],
    payee: Any,
    status: PayoutStatus,
    txid: str | None,
    result: Mapping[str, Any] | None,
    error_code: str | None = None,
) -> tuple[str | None, str | None]:
    """Best-effort payout/receipt row so the weekly cap sees this payment.

    Returns ``(receipt_id, payout_id)``. A ledger write failure must never turn a
    sent transaction into a retry.
    """
    result = dict(result or {})
    quote_id = str(quote.get("quote_id") or quote.get("id") or f"q_{uuid.uuid4().hex[:16]}")
    amount_in = int(quote.get("amount_in_usdc") or 0)
    amount_out = int(quote.get("amount_out_cngn") or 0)
    payout_id = new_id("po")
    receipt_id: str | None = None
    store = ctx.store
    try:
        if status == PayoutStatus.SETTLED and txid:
            receipt_id = new_id("rc")
        store.payouts.create(
            Payout(
                id=payout_id,
                quote_id=quote_id,
                payer=ctx.payer,
                payee_id=str(policy.get_field(payee, "id") or ""),
                amount_in_usdc=amount_in,
                amount_out_cngn=amount_out,
                status=status,
                txid=txid,
                receipt_id=receipt_id,
                error_code=error_code,
                created_at=utcnow_iso(),
                updated_at=utcnow_iso(),
            )
        )
        if status == PayoutStatus.SETTLED and txid and receipt_id:
            memo = result.get("memo")
            if not memo and result.get("memo_json") is not None:
                memo = json.dumps(
                    result.get("memo_json"), sort_keys=True, separators=(",", ":")
                )
            memo = str(memo or "")
            legs = result.get("legs")
            if not isinstance(legs, list):
                legs = []
            store.receipts.create(
                Receipt(
                    id=receipt_id,
                    payout_id=payout_id,
                    txid=str(txid),
                    memo_hash=str(result.get("memo_hash") or ""),
                    memo=memo,
                    legs=[dict(leg) if isinstance(leg, Mapping) else {"value": leg} for leg in legs],
                    slot=int(result.get("slot") or 0),
                    verified=bool(result.get("verified", False)),
                    created_at=utcnow_iso(),
                )
            )
    except Exception as exc:  # noqa: BLE001 - the chain result must survive
        ctx.note(f"ledger write failed: {type(exc).__name__}")
        return None, None
    return receipt_id, payout_id


# ------------------------------------------------------------------- tools
def _tool_get_rate(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    if ctx.rate_provider is None:
        rate = desk_rate(ctx.desk)
        return ToolResult(
            name=TOOL_GET_RATE,
            ok=True,
            action="observed",
            code="OK",
            message="rate read from the desk",
            data=rate,
        )
    try:
        rate = dict(ctx.rate_provider() or {})
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            policy.REASON_RATE_UNAVAILABLE,
            "rate source failed",
            {"error": type(exc).__name__},
        ) from exc
    if int(rate.get("rate_micro") or 0) <= 0:
        raise ToolError(policy.REASON_RATE_UNAVAILABLE, "rate source returned no rate")
    return ToolResult(
        name=TOOL_GET_RATE,
        ok=True,
        action="observed",
        code="OK",
        message="rate read",
        data=rate,
    )


def _tool_get_rule(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    try:
        rule = ctx.store.rules.latest(ctx.payer)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE, "cannot read rules", {"error": type(exc).__name__}
        ) from exc
    if rule is None:
        raise ToolError(
            policy.REASON_RULE_MISSING, "payer has no active signed rule"
        )
    data = {
        "id": rule.id,
        "payer": rule.payer,
        "per_payout_cap_usdc": rule.per_payout_cap_usdc,
        "weekly_cap_usdc": rule.weekly_cap_usdc,
        "min_rate_micro": rule.min_rate_micro,
        "approval_threshold_usdc": rule.approval_threshold_usdc,
        "payee_allowlist": list(rule.payee_allowlist),
        "expires_at": rule.expires_at,
        "version": rule.version,
        "active": rule.active,
    }
    return ToolResult(
        name=TOOL_GET_RULE,
        ok=True,
        action="observed",
        code="OK",
        message="rule read",
        data=data,
    )


def _tool_list_payees(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    try:
        payees = ctx.store.payees.list(ctx.payer)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE, "cannot read payees", {"error": type(exc).__name__}
        ) from exc
    return ToolResult(
        name=TOOL_LIST_PAYEES,
        ok=True,
        action="observed",
        code="OK",
        message=f"{len(payees)} payees",
        data={
            "payees": [
                {
                    "id": payee.id,
                    "name": payee.name,
                    "wallet": payee.wallet,
                    "allowlisted": bool(payee.allowlisted),
                }
                for payee in payees
            ]
        },
    )


def _tool_quote(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    payee = _resolve_payee(ctx, arguments)
    amount = _resolve_amount(ctx, arguments)
    if amount <= 0:
        raise ToolError(CODE_AMOUNT_INVALID, "amount must be greater than zero")
    try:
        quote = ctx.desk.quote(amount)
    except DeskError as exc:
        raise ToolError(exc.code, exc.message, exc.detail) from exc
    if not isinstance(quote, Mapping):
        raise ToolError(policy.REASON_QUOTE_INVALID, "desk returned no quote")
    try:
        rule = ctx.store.rules.latest(ctx.payer)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE, "cannot read rules", {"error": type(exc).__name__}
        ) from exc
    threshold = int(getattr(rule, "approval_threshold_usdc", 0) or 0) if rule else 0
    data = _compact_quote(quote)
    data.update(
        {
            "payee_id": policy.get_field(payee, "id"),
            "payee_name": policy.get_field(payee, "name"),
            "approval_required": bool(threshold > 0 and amount > threshold),
            "approval_threshold_usdc": threshold,
            "amount_usdc": format_amount_usdc(amount),
        }
    )
    return ToolResult(
        name=TOOL_QUOTE,
        ok=True,
        action="quoted",
        code="OK",
        message="firm quote",
        data=data,
        quote=quote,
    )


def _tool_pay_vault(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    if ctx.paid_this_run:
        raise ToolError(
            policy.REASON_ONE_ACTION,
            "the agent already submitted one payout this run",
        )

    payee = _resolve_payee(ctx, arguments)
    amount = _resolve_amount(ctx, arguments)

    try:
        quote = ctx.desk.quote(amount)
    except DeskError as exc:
        raise ToolError(exc.code, exc.message, exc.detail) from exc
    if not isinstance(quote, Mapping):
        raise ToolError(policy.REASON_QUOTE_INVALID, "desk returned no quote")

    try:
        rule = ctx.store.rules.latest(ctx.payer)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE, "cannot read rules", {"error": type(exc).__name__}
        ) from exc
    spent = _weekly_spend(ctx)
    unknown = _unknown_for(ctx, str(policy.get_field(payee, "id")), amount)
    decision = policy.evaluate(
        rule=rule,
        payee=payee,
        amount_in_usdc=amount,
        quote=quote,
        spent_week_usdc=spent,
        config=ctx.config,
        now=ctx.now or None,
        paid_this_run=ctx.paid_this_run,
        unresolved_unknown=unknown,
    )
    if not decision.allowed:
        return ToolResult(
            name=TOOL_PAY_VAULT,
            ok=False,
            action="held",
            code=decision.reason,
            message=decision.message,
            data={
                "policy": decision.to_dict(),
                "amount_usdc": format_amount_usdc(amount),
                "payee_id": policy.get_field(payee, "id"),
            },
            quote=quote,
        )

    # Build explicitly in vault mode. There is no payer signature and no
    # arbitrary destination: ``payee.wallet`` is the only recipient.
    try:
        build_kwargs: dict[str, Any] = {"mode": "vault"}
        if ctx.vault is not None:
            build_kwargs["vault"] = ctx.vault
        built = ctx.desk.build(
            ctx.payer,
            str(policy.get_field(payee, "wallet")),
            quote,
            **build_kwargs,
        )
    except TypeError as exc:
        raise ToolError(
            CODE_VAULT_UNSUPPORTED,
            "desk does not support vault mode",
            {"error": str(exc)},
        ) from exc
    except DeskError as exc:
        raise ToolError(exc.code, exc.message, exc.detail) from exc

    if not isinstance(built, Mapping):
        raise ToolError(CODE_VAULT_UNSUPPORTED, "desk returned no built transaction")
    tx_base64 = built.get("tx_base64") or built.get("unsigned_tx")
    if not isinstance(tx_base64, str) or not tx_base64.strip():
        raise ToolError(CODE_VAULT_UNSUPPORTED, "desk returned no unsigned transaction")
    if str(built.get("mode") or "vault") != "vault":
        raise ToolError(CODE_VAULT_UNSUPPORTED, "desk built a non-vault transaction")
    if built.get("payer_required") is True:
        raise ToolError(
            CODE_VAULT_UNSUPPORTED,
            "desk says this fill needs a payer signature; the agent will not pay",
        )

    try:
        submitted = ctx.desk.submit(tx_base64, mode="vault")
    except TypeError as exc:
        raise ToolError(
            CODE_VAULT_UNSUPPORTED,
            "desk does not support vault-mode submit",
            {"error": str(exc)},
        ) from exc
    except DeskError as exc:
        if exc.code == CODE_UNKNOWN_OUTCOME:
            # The transaction may have landed. Record it and stop: never retry.
            _record_ledger(
                ctx,
                quote=quote,
                payee=payee,
                status=PayoutStatus.UNKNOWN,
                txid=exc.txid,
                result=None,
                error_code=CODE_UNKNOWN_OUTCOME,
            )
            return ToolResult(
                name=TOOL_PAY_VAULT,
                ok=False,
                action="unknown",
                code=CODE_UNKNOWN_OUTCOME,
                message=(
                    "payout outcome is unknown; it will not be retried "
                    "automatically"
                ),
                data={
                    "policy": decision.to_dict(),
                    "txid": exc.txid,
                    "amount_usdc": format_amount_usdc(amount),
                    "payee_id": policy.get_field(payee, "id"),
                },
                quote=quote,
                txid=exc.txid,
            )
        raise ToolError(exc.code, exc.message, exc.detail) from exc

    if not isinstance(submitted, Mapping):
        raise ToolError(CODE_UNKNOWN_OUTCOME, "desk returned no submit result")

    txid = submitted.get("txid") or submitted.get("signature")
    if not isinstance(txid, str) or not txid:
        # We cannot prove the transaction did not land. Treat as unknown.
        _record_ledger(
            ctx,
            quote=quote,
            payee=payee,
            status=PayoutStatus.UNKNOWN,
            txid=None,
            result=submitted,
            error_code=CODE_UNKNOWN_OUTCOME,
        )
        return ToolResult(
            name=TOOL_PAY_VAULT,
            ok=False,
            action="unknown",
            code=CODE_UNKNOWN_OUTCOME,
            message="desk returned no txid; outcome is unknown and will not be retried",
            data={"policy": decision.to_dict()},
            quote=quote,
        )

    receipt_id, payout_id = _record_ledger(
        ctx,
        quote=quote,
        payee=payee,
        status=PayoutStatus.SETTLED,
        txid=str(txid),
        result=submitted,
    )
    ctx.paid_this_run = True
    return ToolResult(
        name=TOOL_PAY_VAULT,
        ok=True,
        action="paid",
        code="OK",
        message="vault payout submitted",
        data={
            "policy": decision.to_dict(),
            "amount_usdc": format_amount_usdc(amount),
            "amount_out_cngn": int(quote.get("amount_out_cngn") or 0),
            "rate_micro": int(quote.get("rate_micro") or 0),
            "payee_id": policy.get_field(payee, "id"),
            "payee_name": policy.get_field(payee, "name"),
            "receipt_id": receipt_id,
            "payout_id": payout_id,
            "slot": submitted.get("slot"),
            "mode": "vault",
            "payer_signature": False,
        },
        quote=quote,
        txid=str(txid),
    )


def _tool_hold(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    reason = arguments.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ToolError(CODE_TOOL_MISSING_ARGUMENT, "hold requires a short reason")
    code = reason.strip().upper().replace(" ", "_")[:64]
    detail = arguments.get("detail")
    if detail is not None and not isinstance(detail, str):
        raise ToolError(CODE_TOOL_INVALID_ARGUMENT, "hold.detail must be a string")
    return ToolResult(
        name=TOOL_HOLD,
        ok=True,
        action="held",
        code=code or CODE_MODEL_HOLD,
        message=(detail or reason).strip()[:300],
        data={"reason": code or CODE_MODEL_HOLD, "detail": detail},
    )


def _find_receipt(ctx: ToolContext, arguments: Mapping[str, Any]) -> Receipt | None:
    receipt_id = arguments.get("receipt_id")
    payout_id = arguments.get("payout_id")
    txid = arguments.get("txid")
    if receipt_id:
        return ctx.store.receipts.get(str(receipt_id))
    if payout_id:
        return ctx.store.receipts.get_by_payout(str(payout_id))
    if txid:
        for receipt in ctx.store.receipts.list(limit=500):
            if receipt.txid == str(txid):
                return receipt
    return None


def _tool_receipt(ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolResult:
    if not any(arguments.get(key) for key in ("receipt_id", "payout_id", "txid")):
        raise ToolError(
            CODE_TOOL_MISSING_ARGUMENT,
            "receipt requires receipt_id, payout_id or txid",
        )
    try:
        receipt = _find_receipt(ctx, arguments)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            CODE_STORE_UNAVAILABLE,
            "cannot read receipts",
            {"error": type(exc).__name__},
        ) from exc
    if receipt is None:
        raise ToolError(CODE_RECEIPT_NOT_FOUND, "receipt not found")
    return ToolResult(
        name=TOOL_RECEIPT,
        ok=True,
        action="observed",
        code="OK",
        message="receipt found",
        data={
            "receipt_id": receipt.id,
            "payout_id": receipt.payout_id,
            "txid": receipt.txid,
            "memo_hash": receipt.memo_hash,
            "slot": receipt.slot,
            "verified": bool(receipt.verified),
            "legs": list(receipt.legs),
        },
    )


_HANDLERS: dict[str, Callable[[ToolContext, Mapping[str, Any]], ToolResult]] = {
    TOOL_GET_RATE: _tool_get_rate,
    TOOL_GET_RULE: _tool_get_rule,
    TOOL_LIST_PAYEES: _tool_list_payees,
    TOOL_QUOTE: _tool_quote,
    TOOL_PAY_VAULT: _tool_pay_vault,
    TOOL_HOLD: _tool_hold,
    TOOL_RECEIPT: _tool_receipt,
}


def validate_arguments(name: str, arguments: Any) -> dict[str, Any]:
    """Reject unknown tools, non-object arguments and stray keys."""
    if name not in TOOL_NAMES:
        raise ToolError(
            CODE_TOOL_NOT_ALLOWED,
            f"tool {name!r} is not in the agent's closed tool set",
            {"allowed": sorted(TOOL_NAMES)},
        )
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise ToolError(CODE_TOOL_INVALID_ARGUMENT, "tool arguments must be an object")
    args = dict(arguments)
    allowed = _TOOL_ARGUMENTS[name]
    unknown = sorted(set(args) - set(allowed))
    if unknown:
        raise ToolError(
            CODE_TOOL_INVALID_ARGUMENT,
            "tool received arguments it does not accept",
            {"tool": name, "unexpected": unknown, "allowed": sorted(allowed)},
        )
    return args


def validate_decision_arguments(name: str, arguments: Any) -> dict[str, Any]:
    """Validate the two-tool decision schema: ``{"reason": string}`` only."""
    if name not in DECISION_TOOL_NAMES:
        raise ToolError(
            CODE_TOOL_NOT_ALLOWED,
            f"tool {name!r} is not one of the two decision actions",
            {"allowed": sorted(DECISION_TOOL_NAMES)},
        )
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise ToolError(CODE_TOOL_INVALID_ARGUMENT, "tool arguments must be an object")
    args = dict(arguments)
    unexpected = sorted(set(args) - {"reason"})
    if unexpected:
        raise ToolError(
            CODE_TOOL_INVALID_ARGUMENT,
            "decision tools accept only a reason",
            {"tool": name, "unexpected": unexpected, "allowed": ["reason"]},
        )
    reason = args.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ToolError(
            CODE_TOOL_MISSING_ARGUMENT,
            "a non-empty reason is required",
            {"tool": name},
        )
    return {"reason": reason.strip()}


def execute_decision(ctx: ToolContext, name: str, arguments: Any) -> ToolResult:
    """Run one decision action from the two-tool model payload.

    ``pay_vault`` uses the payee and amount pinned on ``ctx``; ``hold`` records
    the model's reason. The full seven handlers remain available through
    :func:`execute` for direct/operator/test use.
    """
    args = validate_decision_arguments(name, arguments)
    reason = args["reason"]
    if name == TOOL_HOLD:
        return _tool_hold(ctx, {"reason": reason})

    result = _tool_pay_vault(ctx, {})
    data = dict(result.data)
    data["model_reason"] = reason
    return ToolResult(
        name=result.name,
        ok=result.ok,
        action=result.action,
        code=result.code,
        message=result.message,
        data=data,
        quote=result.quote,
        txid=result.txid,
    )


def execute(ctx: ToolContext, name: str, arguments: Any) -> ToolResult:
    """Validate and run exactly one tool call."""
    args = validate_arguments(name, arguments)
    handler = _HANDLERS[name]
    return handler(ctx, args)


__all__ = [
    "CODE_AMOUNT_INVALID",
    "CODE_AMOUNT_MISMATCH",
    "CODE_AMOUNT_REQUIRED",
    "CODE_MODEL_HOLD",
    "CODE_PAYEE_MISMATCH",
    "CODE_PAYEE_REQUIRED",
    "CODE_RECEIPT_NOT_FOUND",
    "CODE_STORE_UNAVAILABLE",
    "CODE_TOOL_INVALID_ARGUMENT",
    "CODE_TOOL_MISSING_ARGUMENT",
    "CODE_TOOL_NOT_ALLOWED",
    "CODE_UNKNOWN_OUTCOME",
    "CODE_VAULT_UNSUPPORTED",
    "DECISION_TOOL_NAMES",
    "DECISION_TOOL_SPECS",
    "TOOL_HOLD",
    "TOOL_NAMES",
    "TOOL_PAY_VAULT",
    "TOOL_SPECS",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "desk_rate",
    "execute",
    "execute_decision",
    "format_amount_usdc",
    "make_rate_provider",
    "parse_amount_usdc",
    "validate_arguments",
    "validate_decision_arguments",
]
