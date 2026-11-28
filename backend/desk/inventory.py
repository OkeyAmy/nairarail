"""Desk inventory and P&L counters.

All amounts are integer base units (6 decimals). No floats anywhere: every
counter is an int, every timestamp is an ISO-8601 UTC string.

The inventory is the desk's own view of its token accounts. It is authoritative
for quoting between fills and is reconciled from chain balances on ``sync()``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def now_iso(now: float | None = None) -> str:
    """UTC ISO-8601 with a Z suffix, second precision."""
    if now is None:
        dt = datetime.now(timezone.utc)
    else:
        dt = datetime.fromtimestamp(now, tz=timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Inventory:
    """Balances plus fill/P&L counters for one desk."""

    usdc: int = 0
    cngn: int = 0
    fills: int = 0
    failed: int = 0
    unknown: int = 0
    volume_in_usdc: int = 0
    volume_out_cngn: int = 0
    fees_usdc: int = 0
    last_txid: str | None = None
    last_fill_at: str | None = None
    updated_at: str = field(default_factory=now_iso)
    applied_txids: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- balances

    def set_balances(self, usdc: int, cngn: int, now: float | None = None) -> None:
        if usdc < 0 or cngn < 0:
            raise ValueError("inventory balances cannot be negative")
        self.usdc = int(usdc)
        self.cngn = int(cngn)
        self.updated_at = now_iso(now)

    def can_cover(self, cngn_amount: int) -> bool:
        return cngn_amount >= 0 and self.cngn >= cngn_amount

    # ------------------------------------------------------------------- fills

    def is_applied(self, txid: str) -> bool:
        return txid in self.applied_txids

    def apply_fill(
        self,
        *,
        usdc_in: int,
        cngn_out: int,
        fee_usdc: int,
        txid: str,
        now: float | None = None,
    ) -> bool:
        """Apply one settled fill. Returns False if this txid was already applied."""
        if self.is_applied(txid):
            return False
        if usdc_in < 0 or cngn_out < 0 or fee_usdc < 0:
            raise ValueError("fill amounts cannot be negative")
        self.usdc += int(usdc_in)
        self.cngn -= int(cngn_out)
        self.fills += 1
        self.volume_in_usdc += int(usdc_in)
        self.volume_out_cngn += int(cngn_out)
        self.fees_usdc += int(fee_usdc)
        self.last_txid = txid
        self.last_fill_at = now_iso(now)
        self.updated_at = self.last_fill_at
        self.applied_txids.append(txid)
        # Bound memory; only recent txids matter for idempotency.
        if len(self.applied_txids) > 512:
            del self.applied_txids[:-512]
        return True

    def record_failure(self, code: str, now: float | None = None) -> None:
        if code == "UNKNOWN_OUTCOME":
            self.unknown += 1
        else:
            self.failed += 1
        self.updated_at = now_iso(now)

    # ------------------------------------------------------------------- views

    def balances(self) -> dict[str, int]:
        return {"usdc": self.usdc, "cngn": self.cngn}

    def pnl(self) -> dict[str, Any]:
        return {
            "fills": self.fills,
            "failed": self.failed,
            "unknown": self.unknown,
            "volume_in_usdc": self.volume_in_usdc,
            "volume_out_cngn": self.volume_out_cngn,
            "fees_usdc": self.fees_usdc,
            "last_txid": self.last_txid,
            "last_fill_at": self.last_fill_at,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "usdc": self.usdc,
            "cngn": self.cngn,
            "updated_at": self.updated_at,
            "pnl": self.pnl(),
        }
