"""Test doubles for the B2 ports.

They implement the documented desk/chain surface with deterministic money math
and no network. Failure modes are opt-in constructor flags.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any

from nacl.signing import SigningKey

from backend.config import Config
from backend.core.auth import b58encode
from backend.core.errors import (
    CHAIN_ERROR,
    DESK_INVENTORY,
    DESK_PAUSED,
    INSUFFICIENT_USDC,
    NairaError,
    SIMULATION_FAILED,
    UNKNOWN_OUTCOME,
)
from backend.core.models import cngn_for_usdc, min_out_for, spread_fee_usdc


def make_keypair() -> tuple[SigningKey, str]:
    signing_key = SigningKey.generate()
    wallet = b58encode(bytes(signing_key.verify_key))
    return signing_key, wallet


def dev_headers(wallet: str) -> dict[str, str]:
    return {"X-Dev-Payer": wallet}


PAYER_KEY, PAYER = make_keypair()
PAYEE_KEY, PAYEE_WALLET = make_keypair()
OTHER_PAYER_KEY, OTHER_PAYER = make_keypair()
RECIPIENT_KEY, RECIPIENT_WALLET = make_keypair()


def make_payee(
    client: Any,
    *,
    payer: str = PAYER,
    wallet: str = PAYEE_WALLET,
    name: str = "Ada",
    allowlisted: bool = True,
) -> dict:
    response = client.post(
        "/v1/payees",
        json={"name": name, "wallet": wallet, "allowlisted": allowlisted},
        headers=dev_headers(payer),
    )
    assert response.status_code == 200, response.text
    return response.json()


def make_quote(
    client: Any,
    payee_id: str,
    *,
    payer: str = PAYER,
    amount: int = 5_000_000,
) -> dict:
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee_id, "amount_in_usdc": amount},
        headers=dev_headers(payer),
    )
    assert response.status_code == 200, response.text
    return response.json()


def make_rule(
    client: Any,
    *,
    payer: str = PAYER,
    per_payout_cap_usdc: int = 5_000_000,
    weekly_cap_usdc: int = 20_000_000,
    **overrides: Any,
) -> dict:
    payload = {
        "per_payout_cap_usdc": per_payout_cap_usdc,
        "weekly_cap_usdc": weekly_cap_usdc,
        **overrides,
    }
    response = client.post(
        "/v1/rules", json=payload, headers=dev_headers(payer)
    )
    assert response.status_code == 200, response.text
    return response.json()



def _memo(seed: str) -> str:
    return (
        '{"v":1,"kind":"nairarail.receipt","seed":"' + seed + '","test":true}'
    )


class FakeDesk:
    def __init__(
        self,
        config: Config,
        *,
        paused: bool = False,
        rates_micro: int | None = None,
        usdc: int = 1_000_000_000,
        cngn: int = 100_000_000_000,
        quote_error: NairaError | None = None,
        build_error: NairaError | None = None,
        submit_error: NairaError | None = None,
        simulation_fails: bool = False,
        rate_source: str = "fake",
        rate_at: int | None = None,
        rate_stale: bool = False,
        state_error: NairaError | None = None,
    ) -> None:
        self.config = config
        self.paused = paused
        self.rate_micro = rates_micro if rates_micro is not None else config.rate_micro
        self.rate_out_micro = (
            self.rate_micro * (10_000 - config.spread_bps) // 10_000
        )
        self.rate_source = rate_source
        self.rate_at = rate_at
        self.rate_stale = rate_stale
        self.state_error = state_error
        self.usdc = usdc
        self.cngn = cngn
        self.quote_error = quote_error
        self.build_error = build_error
        self.submit_error = submit_error
        self.simulation_fails = simulation_fails
        self.quotes: list[int] = []
        self.builds: list[str] = []
        self.submits: list[str] = []

    def quote(self, amount_in_usdc: int) -> dict[str, Any]:
        self.quotes.append(amount_in_usdc)
        if self.quote_error is not None:
            raise self.quote_error
        if self.paused:
            raise NairaError(DESK_PAUSED, "desk is paused")
        if amount_in_usdc > self.usdc:
            raise NairaError(INSUFFICIENT_USDC, "payer USDC balance is too low")
        amount_out = cngn_for_usdc(amount_in_usdc, self.rate_micro)
        if amount_out > self.cngn:
            raise NairaError(DESK_INVENTORY, "desk cNGN inventory is short")
        return {
            "rate_micro": self.rate_micro,
            "spread_bps": self.config.spread_bps,
            "amount_out_cngn": amount_out,
            "min_out_cngn": min_out_for(amount_out, self.config.min_out_bps),
            "fee_usdc": spread_fee_usdc(amount_in_usdc, self.config.spread_bps),
            "expires_at": 4_000_000_000,
            "desk": self.config.desk_wallet,
        }

    def build(self, payer: str, recipient: str, quote: Any) -> dict[str, Any]:
        if self.build_error is not None:
            raise self.build_error
        if self.simulation_fails:
            raise NairaError(SIMULATION_FAILED, "simulation failed: missing ATA")
        amount_in = int(quote.amount_in_usdc)
        amount_out = int(quote.amount_out_cngn)
        memo = _memo(f"{payer}:{recipient}:{amount_in}:{amount_out}")
        self.builds.append(str(quote.id))
        return {
            "tx_base64": f"unsigned-{quote.id}",
            "memo": memo,
            "memo_hash": hashlib.sha256(memo.encode()).hexdigest(),
            "blockhash": "fake-blockhash",
            "last_valid_block_height": 123,
            "legs": [
                {
                    "asset": "USDC",
                    "mint": self.config.usdc_mint,
                    "amount": amount_in,
                    "from": payer,
                    "to": self.config.desk_wallet,
                },
                {
                    "asset": "cNGN",
                    "mint": self.config.cngn_mint,
                    "amount": amount_out,
                    "from": self.config.desk_wallet,
                    "to": recipient,
                },
            ],
        }

    def submit(self, signed_tx: str) -> dict[str, Any]:
        if self.submit_error is not None:
            raise self.submit_error
        self.submits.append(signed_tx)
        txid = "tx_" + secrets.token_hex(8)
        memo = _memo(txid)
        return {
            "txid": txid,
            "slot": 42,
            "memo": memo,
            "memo_hash": hashlib.sha256(memo.encode()).hexdigest(),
            "legs": [
                {"asset": "USDC", "amount": 5_000_000},
                {"asset": "cNGN", "amount": 7_000_000_000},
            ],
            "balances": {"usdc": self.usdc, "cngn": self.cngn},
        }

    def state(self) -> dict[str, Any]:
        if self.state_error is not None:
            raise self.state_error
        if self.paused:
            raise NairaError(DESK_PAUSED, "desk is paused")
        rate_at = self.rate_at if self.rate_at is not None else int(time.time())
        return {
            "usdc": self.usdc,
            "cngn": self.cngn,
            "rate_micro": self.rate_micro,
            "rate_out_micro": self.rate_out_micro,
            "rate_source": self.rate_source,
            "rate_at": rate_at,
            "rate_stale": self.rate_stale,
            "rate_expires_at": rate_at + 30,
            "spread_bps": self.config.spread_bps,
            "max_usdc": self.config.max_payout_usdc,
            "paused": False,
            "updated_at": "2026-11-28T00:00:00Z",
        }

    def balances(self, wallet: str) -> dict[str, Any]:
        return {"usdc": self.usdc, "cngn": self.cngn, "sol": 1_000_000_000}


class FakeChain:
    def __init__(
        self,
        config: Config,
        *,
        unknown_on_submit: bool = False,
        submit_error: NairaError | None = None,
    ) -> None:
        self.config = config
        self.unknown_on_submit = unknown_on_submit
        self.submit_error = submit_error
        self.builds: list[dict[str, Any]] = []
        self.submits: list[dict[str, Any]] = []

    def balances(self, wallet: str) -> dict[str, Any]:
        return {"usdc": 10_000_000, "cngn": 20_000_000_000, "sol": 1_000_000_000}

    def build_fill(
        self,
        *,
        payer: str,
        desk: str,
        recipient: str,
        usdc: int,
        cngn: int,
        rate_micro: int,
        nonce: int | str,
    ) -> dict[str, Any]:
        request = {
            "payer": payer,
            "desk": desk,
            "recipient": recipient,
            "usdc": usdc,
            "cngn": cngn,
            "rate_micro": rate_micro,
            "nonce": nonce,
        }
        self.builds.append(request)
        memo = _memo(f"{payer}:{recipient}:{usdc}:{cngn}:{nonce}")
        return {
            "tx_base64": f"unsigned-chain-{len(self.builds)}",
            "memo": memo,
            "memo_hash": hashlib.sha256(memo.encode()).hexdigest(),
            "legs": [
                {"asset": "USDC", "amount": usdc, "from": payer, "to": desk},
                {"asset": "cNGN", "amount": cngn, "from": desk, "to": recipient},
            ],
        }

    def submit_fill(
        self, tx_base64: str, *, sign_payer: bool = False
    ) -> dict[str, Any]:
        self.submits.append({"tx": tx_base64, "sign_payer": sign_payer})
        if self.submit_error is not None:
            raise self.submit_error
        if self.unknown_on_submit:
            raise NairaError(UNKNOWN_OUTCOME, "confirmation timed out")
        txid = "chain_" + secrets.token_hex(8)
        memo = _memo(txid)
        return {
            "txid": txid,
            "slot": 99,
            "memo": memo,
            "memo_hash": hashlib.sha256(memo.encode()).hexdigest(),
            "legs": [
                {"asset": "USDC", "amount": 5_000_000},
                {"asset": "cNGN", "amount": 7_000_000_000},
            ],
            "balances": {"usdc": 1_000_000, "cngn": 1_000_000},
        }

    def verify_receipt(self, txid: str, memo_hash: str) -> dict[str, Any]:
        return {"ok": True, "memo_hash": memo_hash, "slot": 99, "legs": []}

    def health(self) -> dict[str, Any]:
        return {"ok": True, "cluster": self.config.cluster}


__all__ = ["FakeChain", "FakeDesk", "CHAIN_ERROR"]
