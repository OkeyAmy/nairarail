"""Domain views used by the worker.

The worker never imports B1's ORM. It reads the HTTP contract in
``backend/INTERFACE.md`` and normalises it into these small views. That keeps the
worker runnable while B1/B2 are still being built, and it keeps the tests honest:
they inject fakes for the same shapes the API promises.

Money is always **integer base units** (6 decimals). Rates are **integer micro**
naira per USD (``1400_000000``). No floats anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

USDC_DECIMALS = 6
BASE_UNITS = 10**USDC_DECIMALS

#: Payout statuses from the contract.
PAYOUT_STATUSES = (
    "quoted",
    "built",
    "signed",
    "submitted",
    "settled",
    "failed",
    "held",
    "unknown",
)

#: Statuses that mean value may have left the payer. Used for cap accounting.
SPEND_STATUSES = ("built", "signed", "submitted", "settled", "unknown")

#: A payout in one of these states must never be re-submitted by the worker.
TERMINAL_STATUSES = ("settled", "failed", "held", "unknown")


def utcnow() -> datetime:
    """Timezone-aware UTC now."""
    return datetime.now(timezone.utc)


def parse_dt(value: Any) -> datetime | None:
    """Parse the datetime shapes the API may return.

    Accepts ISO-8601 strings (``Z`` suffix included), epoch seconds/millis, and
    ``datetime`` objects. Returns ``None`` for anything unparseable so a bad row
    fails a single schedule instead of the whole loop.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        # Heuristic: milliseconds if it looks too far in the future for seconds.
        seconds = value / 1000.0 if value > 10_000_000_000 else float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def base_units_to_usdc(amount: int) -> str:
    """Render base units as a decimal string without floats."""
    sign = "-" if amount < 0 else ""
    whole, frac = divmod(abs(int(amount)), BASE_UNITS)
    return f"{sign}{whole}.{frac:0{USDC_DECIMALS}d}"


def usdc_to_base_units(value: str | int) -> int:
    """Parse a USDC decimal string exactly (``"0.1"`` -> ``100000``)."""
    from decimal import Decimal, InvalidOperation

    try:
        dec = Decimal(str(value).strip())
    except InvalidOperation as exc:  # pragma: no cover - defensive
        raise ValueError(f"not a decimal amount: {value!r}") from exc
    scaled = dec * BASE_UNITS
    if scaled != scaled.to_integral_value():
        raise ValueError(f"amount has more than {USDC_DECIMALS} decimals: {value!r}")
    return int(scaled)


def week_start(now: datetime) -> datetime:
    """Monday 00:00 UTC of the week containing ``now``."""
    now = now.astimezone(timezone.utc)
    start = now - timedelta(days=now.weekday())
    return start.replace(hour=0, minute=0, second=0, microsecond=0)


def _first(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _normalise_allowlist(value: Any) -> list[str]:
    if not value:
        return []
    out: list[str] = []
    if isinstance(value, Mapping):
        value = list(value.keys())
    if not isinstance(value, (list, tuple, set)):
        return []
    for entry in value:
        if isinstance(entry, str):
            out.append(entry)
        elif isinstance(entry, Mapping):
            ident = _first(entry, "payee_id", "id", "wallet")
            if ident:
                out.append(str(ident))
    return out


@dataclass(frozen=True)
class RuleView:
    """A payer's signed rule, as a read-only view."""

    id: str
    payer: str
    per_payout_cap_usdc: int = 0
    weekly_cap_usdc: int = 0
    min_rate_micro: int = 0
    approval_threshold_usdc: int = 0
    payee_allowlist: tuple[str, ...] = ()
    expires_at: str | None = None
    version: int = 0
    signature: str | None = None

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "RuleView":
        return cls(
            id=str(_first(raw, "id", "rule_id", default="")),
            payer=str(_first(raw, "payer", "wallet", default="")),
            per_payout_cap_usdc=_as_int(_first(raw, "per_payout_cap_usdc", "per_payout_cap")),
            weekly_cap_usdc=_as_int(_first(raw, "weekly_cap_usdc", "weekly_cap")),
            min_rate_micro=_as_int(_first(raw, "min_rate_micro", "minimum_rate_micro")),
            approval_threshold_usdc=_as_int(
                _first(raw, "approval_threshold_usdc", "approval_threshold")
            ),
            payee_allowlist=tuple(
                _normalise_allowlist(_first(raw, "payee_allowlist", "allowlist"))
            ),
            expires_at=iso(parse_dt(_first(raw, "expires_at", "expiry"))),
            version=_as_int(_first(raw, "version", default=0)),
            signature=_first(raw, "signature"),
        )

    def allows_payee(self, payee_id: str) -> bool:
        # An empty allowlist means "no allowlist configured", not "deny all".
        return not self.payee_allowlist or payee_id in self.payee_allowlist

    def is_expired(self, now: datetime) -> bool:
        expiry = parse_dt(self.expires_at)
        return expiry is not None and expiry <= now


@dataclass(frozen=True)
class QuoteView:
    id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    rate_micro: int
    amount_out_cngn: int
    min_out_cngn: int = 0
    fee_usdc: int = 0
    spread_bps: int = 0
    expires_at: str | None = None
    desk: str | None = None
    status: str = "quoted"

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "QuoteView":
        return cls(
            id=str(_first(raw, "id", "quote_id", default="")),
            payer=str(_first(raw, "payer", default="")),
            payee_id=str(_first(raw, "payee_id", default="")),
            amount_in_usdc=_as_int(_first(raw, "amount_in_usdc", "amount_in")),
            rate_micro=_as_int(_first(raw, "rate_micro", "rate")),
            amount_out_cngn=_as_int(_first(raw, "amount_out_cngn", "amount_out")),
            min_out_cngn=_as_int(_first(raw, "min_out_cngn", "min_out")),
            fee_usdc=_as_int(_first(raw, "fee_usdc", "fee")),
            spread_bps=_as_int(_first(raw, "spread_bps")),
            expires_at=iso(parse_dt(_first(raw, "expires_at"))),
            desk=_first(raw, "desk"),
            status=str(_first(raw, "status", default="quoted")),
        )

    def is_expired(self, now: datetime) -> bool:
        expiry = parse_dt(self.expires_at)
        return expiry is not None and expiry <= now


@dataclass(frozen=True)
class PayoutView:
    id: str
    quote_id: str = ""
    payer: str = ""
    payee_id: str = ""
    amount_in_usdc: int = 0
    amount_out_cngn: int = 0
    status: str = "quoted"
    txid: str | None = None
    receipt_id: str | None = None
    error_code: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> "PayoutView":
        return cls(
            id=str(_first(raw, "id", "payout_id", default="")),
            quote_id=str(_first(raw, "quote_id", default="")),
            payer=str(_first(raw, "payer", default="")),
            payee_id=str(_first(raw, "payee_id", default="")),
            amount_in_usdc=_as_int(_first(raw, "amount_in_usdc", "amount_in")),
            amount_out_cngn=_as_int(_first(raw, "amount_out_cngn", "amount_out")),
            status=str(_first(raw, "status", default="quoted")),
            txid=_first(raw, "txid"),
            receipt_id=_first(raw, "receipt_id", "receipt"),
            error_code=_first(raw, "error_code", "code"),
            created_at=iso(parse_dt(_first(raw, "created_at"))),
            updated_at=iso(parse_dt(_first(raw, "updated_at"))),
        )


@dataclass
class Schedule:
    """A worker-owned recurring payout instruction.

    The contract's ``Rule`` has caps and an allowlist but no cadence, amount or
    payee, so the schedule lives in the worker's own state file. That keeps the
    worker inside its directory and leaves B1's schema alone.
    """

    id: str
    payer: str
    payee_id: str
    amount_in_usdc: int
    cadence: str = "weekly"  # once | daily | weekly | monthly
    due_at: str | None = None
    active: bool = True
    auto_submit: bool = False
    memo: str | None = None
    created_at: str | None = None
    last_run_at: str | None = None
    last_due_at: str | None = None
    last_payout_id: str | None = None
    last_outcome: str | None = None
    defer_until: str | None = None
    attempts: int = 0

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Schedule":
        amount = _first(raw, "amount_in_usdc", "amount_usdc")
        if amount is None and _first(raw, "amount_usdc_decimal") is not None:
            amount = usdc_to_base_units(str(raw["amount_usdc_decimal"]))
        return cls(
            id=str(_first(raw, "id", "schedule_id", default="")),
            payer=str(_first(raw, "payer", default="")),
            payee_id=str(_first(raw, "payee_id", default="")),
            amount_in_usdc=_as_int(amount),
            cadence=str(_first(raw, "cadence", "frequency", default="weekly")).lower(),
            due_at=iso(parse_dt(_first(raw, "due_at", "next_due_at", "start_at"))),
            active=bool(_first(raw, "active", default=True)),
            auto_submit=bool(_first(raw, "auto_submit", default=False)),
            memo=_first(raw, "memo"),
            created_at=iso(parse_dt(_first(raw, "created_at"))),
            last_run_at=iso(parse_dt(_first(raw, "last_run_at"))),
            last_due_at=iso(parse_dt(_first(raw, "last_due_at"))),
            last_payout_id=_first(raw, "last_payout_id"),
            last_outcome=_first(raw, "last_outcome"),
            defer_until=iso(parse_dt(_first(raw, "defer_until"))),
            attempts=_as_int(_first(raw, "attempts", default=0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "payer": self.payer,
            "payee_id": self.payee_id,
            "amount_in_usdc": self.amount_in_usdc,
            "cadence": self.cadence,
            "due_at": self.due_at,
            "active": self.active,
            "auto_submit": self.auto_submit,
            "memo": self.memo,
            "created_at": self.created_at,
            "last_run_at": self.last_run_at,
            "last_due_at": self.last_due_at,
            "last_payout_id": self.last_payout_id,
            "last_outcome": self.last_outcome,
            "defer_until": self.defer_until,
            "attempts": self.attempts,
        }

    def is_due(self, now: datetime) -> bool:
        if not self.active or not self.due_at:
            return False
        due = parse_dt(self.due_at)
        if due is None or due > now:
            return False
        defer = parse_dt(self.defer_until)
        if defer is not None and defer > now:
            return False
        return True


@dataclass
class Outcome:
    """The result of processing one schedule occurrence."""

    schedule_id: str
    due_at: str | None
    action: str  # submitted | built | held | deferred | skipped | uncertain | error
    reason: str | None = None
    payout_id: str | None = None
    quote_id: str | None = None
    rate_micro: int | None = None
    amount_out_cngn: int | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "due_at": self.due_at,
            "action": self.action,
            "reason": self.reason,
            "payout_id": self.payout_id,
            "quote_id": self.quote_id,
            "rate_micro": self.rate_micro,
            "amount_out_cngn": self.amount_out_cngn,
            "detail": self.detail,
        }


@dataclass
class RunSummary:
    started_at: str
    finished_at: str | None = None
    due: int = 0
    outcomes: list[Outcome] = field(default_factory=list)
    notifications: int = 0
    unknown_reviewed: int = 0
    errors: list[str] = field(default_factory=list)
    refresh: dict[str, Any] = field(default_factory=dict)

    def add(self, outcome: Outcome) -> None:
        self.outcomes.append(outcome)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for outcome in self.outcomes:
            counts[outcome.action] = counts.get(outcome.action, 0) + 1
        return {
            "ok": not self.errors,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "due": self.due,
            "counts": counts,
            "unknown_reviewed": self.unknown_reviewed,
            "notifications": self.notifications,
            "errors": list(self.errors),
            "refresh": dict(self.refresh),
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


def coerce_list(payload: Any, *keys: str) -> list[Mapping[str, Any]]:
    """Pull a list of objects out of either ``[...]`` or ``{"rules": [...]}``."""
    if isinstance(payload, list):
        return [entry for entry in payload if isinstance(entry, Mapping)]
    if isinstance(payload, Mapping):
        for key in (*keys, "data", "items", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return [entry for entry in value if isinstance(entry, Mapping)]
        # Some endpoints return a single object; treat it as a one-item list.
        if "id" in payload:
            return [payload]
    return []


def iter_payout_spend(payouts: Iterable[PayoutView], since: datetime) -> int:
    total = 0
    for payout in payouts:
        if payout.status not in SPEND_STATUSES:
            continue
        created = parse_dt(payout.created_at)
        if created is not None and created < since:
            continue
        total += payout.amount_in_usdc
    return total
