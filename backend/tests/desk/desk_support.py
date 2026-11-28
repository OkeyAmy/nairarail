"""Shared fixtures for the desk tests. Import-path safe for pytest and unittest."""

from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
for entry in (str(REPO_ROOT), str(HERE)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from backend.chain.client import ChainError  # noqa: E402
from backend.desk import DeskConfig, DeskService, Inventory  # noqa: E402
from backend.integrations.rates import RateQuote, RateUnavailable  # noqa: E402

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"

DESK_USDC = 5_000_000
DESK_CNGN = 2_969_999_995

SOURCE_RATE_MICRO = 1_400_000_000
SPREAD_BPS = 200
# rate_out = source_rate * (1 - spread) = 1_372_000_000 micro NGN/USD.
RATE_OUT_MICRO = 1_372_000_000

# A fixed instant: 2027-01-15T08:00:00Z.
FIXED_NOW = 1_800_000_000.0

# 0.1 USDC at a 1372 effective rate.
AMOUNT_IN = 100_000
AMOUNT_OUT = 137_200_000
FEE_USDC = 2_000
MIN_OUT = 136_514_000

TXID = "5" * 88


class FakeRateSource:
    """Deterministic RateSource for tests; can be made stale or unavailable."""

    name = "fake"

    def __init__(
        self,
        rate_micro=SOURCE_RATE_MICRO,
        *,
        source="fake",
        stale=False,
        ttl_s=30,
        at=None,
        error=None,
        clock=None,
    ):
        self.rate_micro = rate_micro
        self.source = source
        self.stale = stale
        self.ttl_s = ttl_s
        self.at = at
        self.error = error
        self._clock = clock or (lambda: FIXED_NOW)
        self.calls = 0

    def get_rate(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        now = int(self._clock())
        at = now if self.at is None else int(self.at)
        return RateQuote(
            rate_micro=self.rate_micro,
            source=self.source,
            at=at,
            expires_at=at + self.ttl_s,
            stale=self.stale,
        )


def make_config(**overrides):
    defaults = dict(
        spread_bps=SPREAD_BPS,
        max_usdc=5_000_000,
        min_usdc=10_000,
        slippage_bps=50,
        quote_ttl_s=45,
        max_rate_age_s=300,
        desk_wallet=DESK,
        paused=False,
        auto_sync=False,
        agent_mode="payer",
    )
    defaults.update(overrides)
    return DeskConfig(**defaults)


class FakeChain:
    """Stand-in for ChainClient. Records calls, returns canned results."""

    def __init__(self, usdc=DESK_USDC, cngn=DESK_CNGN):
        self.balances_calls: list[str] = []
        self.build_calls: list[dict] = []
        self.submit_calls: list[dict] = []
        self.balances_result = {"usdc": usdc, "cngn": cngn}
        self.build_error: Exception | None = None
        self.submit_error: Exception | None = None
        self.build_result: dict | None = None
        self.submit_result: dict | None = None

    def balances(self, wallet):
        self.balances_calls.append(wallet)
        if isinstance(self.balances_result, Exception):
            raise self.balances_result
        return dict(self.balances_result)

    def build_fill(self, *, payer, desk, recipient, usdc, cngn, rate_micro, nonce, mode=None):
        self.build_calls.append(
            {
                "payer": payer,
                "desk": desk,
                "recipient": recipient,
                "usdc": usdc,
                "cngn": cngn,
                "rate_micro": rate_micro,
                "nonce": nonce,
                "mode": mode,
            }
        )
        if self.build_error is not None:
            raise self.build_error
        if self.build_result is not None:
            return dict(self.build_result)
        return {
            "ok": True,
            "tx_base64": "ZmFrZS10eA==",
            "memo": "{}",
            "memo_json": {},
            "memo_hash": "a" * 64,
            "blockhash": "EkSnNWid2cvwEVnVx9aBqawnmiCNiDgp3gUdkDPTKN1N",
            "last_valid_block_height": 111_111,
            "legs": [
                {"kind": "usdc", "amount": str(usdc)},
                {"kind": "cngn", "amount": str(cngn)},
            ],
        }

    def submit_fill(self, tx_base64, sign_payer=False, mode=None):
        self.submit_calls.append(
            {"tx_base64": tx_base64, "sign_payer": sign_payer, "mode": mode}
        )
        if self.submit_error is not None:
            raise self.submit_error
        if self.submit_result is not None:
            return dict(self.submit_result)
        return {
            "ok": True,
            "txid": TXID,
            "slot": 527_197_235,
            "memo": "{}",
            "memo_json": {"usdc": str(AMOUNT_IN), "cngn": str(AMOUNT_OUT)},
            "memo_hash": "a" * 64,
            "legs": [
                {"kind": "usdc", "amount": str(AMOUNT_IN)},
                {"kind": "cngn", "amount": str(AMOUNT_OUT)},
            ],
            "usdc": str(AMOUNT_IN),
            "cngn": str(AMOUNT_OUT),
            "balances": {},
        }


def make_desk(
    chain=None,
    *,
    inventory_cngn=DESK_CNGN,
    inventory_usdc=DESK_USDC,
    rate_source=None,
    now=None,
    **overrides,
):
    chain = chain or FakeChain()
    clock_value = FIXED_NOW if now is None else float(now)
    clock = lambda: clock_value  # noqa: E731
    source = rate_source if rate_source is not None else FakeRateSource(clock=clock)
    inventory = Inventory()
    inventory.set_balances(inventory_usdc, inventory_cngn, clock_value)
    desk = DeskService(
        chain,
        make_config(**overrides),
        rate_source=source,
        inventory=inventory,
        clock=clock,
    )
    desk._synced = True
    return desk
