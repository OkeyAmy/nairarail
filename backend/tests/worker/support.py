"""Test support: fakes for the store/desk/chain ports.

They implement exactly the worker's protocols and record calls, so a test can
assert that a hold never reached ``create_payout``, or that a retryable desk
error produced a deferral rather than a payout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence

from backend.worker.models import PayoutView, QuoteView, RuleView, iso, parse_dt
from backend.worker.ports import BackendError

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)


def rule(
    *,
    payer: str = "payer",
    rule_id: str = "rule_1",
    per_payout_cap: int = 5_000_000,
    weekly_cap: int = 20_000_000,
    min_rate: int = 1_390_000_000,
    approval_threshold: int = 0,
    allowlist: Sequence[str] = (),
    expires_at: str | None = "2027-01-01T00:00:00Z",
    version: int = 1,
) -> RuleView:
    return RuleView(
        id=rule_id,
        payer=payer,
        per_payout_cap_usdc=per_payout_cap,
        weekly_cap_usdc=weekly_cap,
        min_rate_micro=min_rate,
        approval_threshold_usdc=approval_threshold,
        payee_allowlist=tuple(allowlist),
        expires_at=expires_at,
        version=version,
    )


def payout(
    *,
    payout_id: str = "pay_1",
    payer: str = "payer",
    payee_id: str = "payee_1",
    amount: int = 100_000,
    status: str = "settled",
    created_at: str | None = None,
    txid: str | None = "tx_1",
) -> PayoutView:
    return PayoutView(
        id=payout_id,
        quote_id="q_existing",
        payer=payer,
        payee_id=payee_id,
        amount_in_usdc=amount,
        amount_out_cngn=amount * 1400,
        status=status,
        txid=txid,
        receipt_id="rcpt_1" if status == "settled" else None,
        created_at=created_at or iso(NOW),
    )


@dataclass
class FakeBackend:
    rules: list[RuleView] = field(default_factory=list)
    payouts: list[PayoutView] = field(default_factory=list)
    rate_micro: int = 1_400_000_000
    spread_bps: int = 200
    desk: dict[str, Any] = field(
        default_factory=lambda: {
            "paused": False,
            "cngn": 10_000_000_000,
            "usdc": 1_000_000_000,
            "rate_micro": 1_400_000_000,
            "spread_bps": 200,
        }
    )

    quote_error: Exception | None = None
    payout_error: Exception | None = None
    payout_status: str = "built"
    payout_error_code: str | None = None
    quote_expires_at: str | None = None
    amount_out_override: int | None = None
    min_out_override: int | None = None

    calls: list[tuple[Any, ...]] = field(default_factory=list)
    created_quotes: list[dict[str, Any]] = field(default_factory=list)
    created_payouts: list[dict[str, Any]] = field(default_factory=list)

    # ---- store ---------------------------------------------------------
    def list_rules(self, payer: str) -> list[RuleView]:
        self.calls.append(("list_rules", payer))
        return [r for r in self.rules if r.payer == payer]

    def list_payouts(
        self,
        payer: str,
        *,
        statuses: Sequence[str] | None = None,
        since: Any = None,
    ) -> list[PayoutView]:
        self.calls.append(("list_payouts", payer, tuple(statuses or ()), since))
        rows = [p for p in self.payouts if p.payer == payer]
        if statuses:
            wanted = {s.lower() for s in statuses}
            rows = [p for p in rows if p.status.lower() in wanted]
        since_dt = parse_dt(since) if since is not None else None
        if since_dt is not None:
            rows = [
                p
                for p in rows
                if parse_dt(p.created_at) is None or parse_dt(p.created_at) >= since_dt
            ]
        return rows

    def create_payout(
        self, quote_id: str, *, auto_submit: bool = False, payer: str | None = None
    ) -> PayoutView:
        self.calls.append(("create_payout", quote_id, auto_submit, payer))
        if self.payout_error is not None:
            raise self.payout_error
        record = {
            "id": f"pay_{len(self.created_payouts) + 1}",
            "quote_id": quote_id,
            "payer": payer or "payer",
            "payee_id": "payee_1",
            "amount_in_usdc": 100_000,
            "amount_out_cngn": 140_000_000,
            "status": self.payout_status,
            "txid": "tx_new" if self.payout_status in {"settled", "submitted"} else None,
            "receipt_id": "rcpt_new" if self.payout_status == "settled" else None,
            "error_code": self.payout_error_code,
            "auto_submit": auto_submit,
            "created_at": iso(NOW),
        }
        self.created_payouts.append(record)
        return PayoutView.from_api(record)

    def get_payout(self, payout_id: str) -> PayoutView:
        for row in self.payouts:
            if row.id == payout_id:
                return row
        raise BackendError("NOT_FOUND", f"payout {payout_id} not found", retryable=False)

    # ---- desk ----------------------------------------------------------
    def create_quote(self, *, payee_id: str, amount_in_usdc: int, payer: str) -> QuoteView:
        self.calls.append(("create_quote", payee_id, amount_in_usdc, payer))
        if self.quote_error is not None:
            raise self.quote_error
        amount_out = amount_in_usdc * self.rate_micro // 1_000_000
        record = {
            "id": f"q_{len(self.created_quotes) + 1}",
            "payer": payer,
            "payee_id": payee_id,
            "amount_in_usdc": amount_in_usdc,
            "rate_micro": self.rate_micro,
            "amount_out_cngn": self.amount_out_override
            if self.amount_out_override is not None
            else amount_out,
            "min_out_cngn": self.min_out_override
            if self.min_out_override is not None
            else amount_out,
            "fee_usdc": 0,
            "spread_bps": self.spread_bps,
            "expires_at": self.quote_expires_at,
            "desk": "desk_test",
        }
        self.created_quotes.append(record)
        return QuoteView.from_api(record)

    def desk_state(self, payer: str | None = None) -> dict[str, Any]:
        self.calls.append(("desk_state", payer))
        return dict(self.desk)

    # convenience for the CLI seam
    def health(self) -> dict[str, Any]:
        return {"ok": True, "cluster": "devnet"}

    # ---- assertions ----------------------------------------------------
    def called(self, name: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call and call[0] == name]


class RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def notify(self, event: dict[str, Any]) -> bool:
        self.events.append(event)
        return True

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]
