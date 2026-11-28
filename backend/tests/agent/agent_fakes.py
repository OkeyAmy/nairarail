"""Fakes and fixtures for the B13 agent tests.

No network, no devnet, no real model. The fake desk mimics the vault-mode parts
of ``DeskService`` and records every call; the fake model returns exactly the
tool call a test asks for. The real SQLite store is used so rule, payee, ledger
and journal behaviour are exercised end to end.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from backend.agent.llm import ModelConfig, ToolCall
from backend.config import Config
from backend.core.store import Store
from backend.desk.service import DeskError

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
PAYEE_WALLET = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"
OTHER_WALLET = "9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3"

PAYEE_ID = "payee_ada"
OTHER_PAYEE_ID = "payee_other"

SOURCE_RATE_MICRO = 1_400_000_000
LOW_RATE_MICRO = 1_300_000_000
MIN_RATE_MICRO = 1_390_000_000

AMOUNT_01 = 100_000  # 0.1 USDC
TXID = "5" * 88
NOW = 1_800_000_000


def make_config(db: Path, **overrides: Any) -> Config:
    values: dict[str, Any] = dict(
        db=str(db),
        cluster="devnet",
        dev_mode=True,
        allow_dev_auth=True,
        rate_ngn_per_usd=1400,
        spread_bps=200,
        max_payout_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
        desk_wallet=DESK,
    )
    values.update(overrides)
    return Config(**values)


def make_store(
    db: Path,
    *,
    per_payout_cap: int = 1_000_000,
    weekly_cap: int = 5_000_000,
    min_rate_micro: int = MIN_RATE_MICRO,
    approval_threshold: int = 0,
    rule_allowlist: Sequence[str] | None = None,
    payee_allowlisted: bool = True,
    expires_at: int | None = NOW + 86_400,
    create_other_payee: bool = False,
) -> tuple[Store, Config]:
    store = Store(db)
    payee = store.payees.create(
        payer=PAYER,
        name="Ada",
        wallet=PAYEE_WALLET,
        allowlisted=payee_allowlisted,
        payee_id=PAYEE_ID,
    )
    if create_other_payee:
        store.payees.create(
            payer=PAYER,
            name="Bola",
            wallet=OTHER_WALLET,
            allowlisted=True,
            payee_id=OTHER_PAYEE_ID,
        )
    allowlist = [payee.id] if rule_allowlist is None else list(rule_allowlist)
    store.rules.create(
        payer=PAYER,
        per_payout_cap_usdc=per_payout_cap,
        weekly_cap_usdc=weekly_cap,
        min_rate_micro=min_rate_micro,
        approval_threshold_usdc=approval_threshold,
        payee_allowlist=allowlist,
        expires_at=expires_at,
    )
    config = make_config(db)
    return store, config


class FakeDesk:
    """A deterministic stand-in for the vault-mode desk."""

    def __init__(self, *, rate_micro: int = SOURCE_RATE_MICRO, spread_bps: int = 200):
        self.rate_micro = rate_micro
        self.spread_bps = spread_bps
        self.quote_calls: list[int] = []
        self.build_calls: list[dict[str, Any]] = []
        self.submit_calls: list[dict[str, Any]] = []
        self.quote_error: Exception | None = None
        self.build_error: Exception | None = None
        self.submit_error: Exception | None = None
        self.submit_result: dict[str, Any] | None = None
        self.last_quote: dict[str, Any] | None = None
        self.counter = 0

    def quote(self, amount_in_usdc: int) -> dict[str, Any]:
        self.quote_calls.append(int(amount_in_usdc))
        if self.quote_error is not None:
            raise self.quote_error
        rate_out = self.rate_micro * (10_000 - self.spread_bps) // 10_000
        amount_out = int(amount_in_usdc) * rate_out // 1_000_000
        min_out = amount_out * 9950 // 10_000
        self.counter += 1
        quote = {
            "quote_id": f"q_test_{self.counter}",
            "status": "quoted",
            "desk": DESK,
            "amount_in_usdc": int(amount_in_usdc),
            "rate_micro": self.rate_micro,
            "rate_out_micro": rate_out,
            "spread_bps": self.spread_bps,
            "amount_out_cngn": amount_out,
            "min_out_cngn": min_out,
            "fee_usdc": int(amount_in_usdc) * self.spread_bps // 10_000,
            "expires_at_epoch": NOW + 45,
            "source": "fake",
            "at": NOW,
        }
        self.last_quote = quote
        return dict(quote)

    def state(self) -> dict[str, Any]:
        return {
            "desk": DESK,
            "rate_micro": self.rate_micro,
            "rate_out_micro": self.rate_micro * (10_000 - self.spread_bps) // 10_000,
            "rate_source": "fake",
            "rate_at": NOW,
            "rate_stale": False,
            "spread_bps": self.spread_bps,
            "paused": False,
        }

    def build(
        self,
        payer: str,
        recipient: str,
        quote: Mapping[str, Any],
        *,
        mode: str | None = None,
    ) -> dict[str, Any]:
        call = {
            "payer": payer,
            "recipient": recipient,
            "quote": dict(quote),
            "mode": mode,
        }
        self.build_calls.append(call)
        if self.build_error is not None:
            raise self.build_error
        if mode != "vault":
            raise AssertionError("the agent must ask for vault mode")
        return {
            "ok": True,
            "mode": "vault",
            "tx_base64": "ZmFrZS12YXVsdC10eA==",
            "memo": json.dumps({"v": 1, "kind": "nairarail.vault-receipt"}),
            "memo_json": {"v": 1, "kind": "nairarail.vault-receipt"},
            "memo_hash": "a" * 64,
            "last_valid_block_height": 123_456,
            "payer_required": False,
            "legs": [
                {"asset": "USDC", "amount": str(quote.get("amount_in_usdc"))},
                {"asset": "cNGN", "amount": str(quote.get("amount_out_cngn"))},
            ],
        }

    def submit(
        self,
        signed_tx: str,
        *,
        sign_payer: bool = False,
        mode: str | None = None,
    ) -> dict[str, Any]:
        call = {"tx": signed_tx, "sign_payer": sign_payer, "mode": mode}
        self.submit_calls.append(call)
        if self.submit_error is not None:
            raise self.submit_error
        if self.submit_result is not None:
            return dict(self.submit_result)
        quote = self.last_quote or {}
        return {
            "ok": True,
            "txid": TXID,
            "slot": 527_197_235,
            "memo": json.dumps({"v": 1, "kind": "nairarail.vault-receipt"}),
            "memo_json": {"v": 1, "kind": "nairarail.vault-receipt"},
            "memo_hash": "a" * 64,
            "legs": [
                {"asset": "USDC", "amount": str(quote.get("amount_in_usdc"))},
                {"asset": "cNGN", "amount": str(quote.get("amount_out_cngn"))},
            ],
            "usdc": str(quote.get("amount_in_usdc")),
            "cngn": str(quote.get("amount_out_cngn")),
            "verified": True,
            "mode": mode,
        }


class FakeLLM:
    """Returns one canned tool call, or raises a canned LLM error."""

    def __init__(
        self,
        name: str | None = None,
        arguments: Mapping[str, Any] | None = None,
        *,
        error: Exception | None = None,
        model: str = "fake-model",
    ):
        self.name = name
        self.arguments = dict(arguments or {})
        self.error = error
        self.config = ModelConfig(model=model, api_key="fake", base_url="http://fake")
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        **kwargs: Any,
    ) -> ToolCall:
        self.calls.append({"messages": list(messages), "tools": list(tools), **kwargs})
        if self.error is not None:
            raise self.error
        if self.name is None:
            raise AssertionError("FakeLLM was not given a tool name")
        return ToolCall(
            name=self.name,
            arguments=dict(self.arguments),
            call_id="call_fake",
            model=self.config.model,
        )


def fake_rate(micro: int = SOURCE_RATE_MICRO):
    def provider() -> dict[str, Any]:
        return {
            "ok": True,
            "rate_micro": micro,
            "rate_out_micro": micro * 9800 // 10_000,
            "source": "fake",
            "at": NOW,
            "expires_at": NOW + 30,
            "stale": False,
            "spread_bps": 200,
            "desk": DESK,
        }

    return provider


def desk_error(code: str, *, txid: str | None = None) -> DeskError:
    detail = {"txid": txid} if txid else None
    return DeskError(code, f"fake {code}", detail)


__all__ = [
    "AMOUNT_01",
    "DESK",
    "FakeDesk",
    "FakeLLM",
    "LOW_RATE_MICRO",
    "MIN_RATE_MICRO",
    "NOW",
    "OTHER_PAYEE_ID",
    "OTHER_WALLET",
    "PAYEE_ID",
    "PAYEE_WALLET",
    "PAYER",
    "SOURCE_RATE_MICRO",
    "TXID",
    "desk_error",
    "fake_rate",
    "make_config",
    "make_store",
]
