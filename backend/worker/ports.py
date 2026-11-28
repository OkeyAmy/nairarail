"""Ports (interfaces) the worker depends on.

Production wiring lives in :mod:`backend.worker.api_client` and talks HTTP to the
services described in ``backend/INTERFACE.md``. Tests inject fakes for the same
methods, which is why the worker has no direct import of B1 or B2.
"""

from __future__ import annotations

from typing import Any, Protocol, Sequence, runtime_checkable

from .models import PayoutView, QuoteView, RuleView

#: Error codes from the contract that mean "the environment was not ready",
#: not "the code is wrong". The worker defers instead of burning the occurrence.
RETRYABLE_CODES = frozenset(
    {
        "DESK_INVENTORY",
        "DESK_PAUSED",
        "QUOTE_EXPIRED",
        "CHAIN_ERROR",
        "SIMULATION_FAILED",
        "NETWORK",
        "TIMEOUT",
        "RATE_UNAVAILABLE",
    }
)


class BackendError(RuntimeError):
    """A typed failure from the store/desk/chain surface."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        detail: Any = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail
        if retryable is None:
            retryable = code in RETRYABLE_CODES or (status is not None and status >= 500)
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "status": self.status,
            "detail": self.detail,
            "retryable": self.retryable,
        }


@runtime_checkable
class StorePort(Protocol):
    """Payer rules and payouts. Backed by ``/v1/rules`` and ``/v1/payouts``."""

    def list_rules(self, payer: str) -> list[RuleView]: ...

    def list_payouts(
        self,
        payer: str,
        *,
        statuses: Sequence[str] | None = None,
        since: Any = None,
    ) -> list[PayoutView]: ...

    def create_payout(
        self, quote_id: str, *, auto_submit: bool = False, payer: str | None = None
    ) -> PayoutView: ...

    def get_payout(self, payout_id: str) -> PayoutView: ...


@runtime_checkable
class DeskPort(Protocol):
    """Quotes and desk state. Backed by ``/v1/quotes`` and ``/v1/desk/state``."""

    def create_quote(self, *, payee_id: str, amount_in_usdc: int, payer: str) -> QuoteView: ...

    def desk_state(self, payer: str | None = None) -> dict[str, Any]: ...


@runtime_checkable
class ChainPort(Protocol):
    """Read-only chain checks. The worker never signs on chain itself."""

    def verify_receipt(self, *, txid: str, memo_hash: str) -> dict[str, Any]: ...


@runtime_checkable
class NotifierPort(Protocol):
    def notify(self, event: dict[str, Any]) -> bool: ...
