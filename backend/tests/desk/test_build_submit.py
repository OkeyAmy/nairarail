"""Build/submit wiring: exact chain arguments, error mapping, no custody."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from desk_support import (  # noqa: E402
    AMOUNT_IN,
    AMOUNT_OUT,
    DESK,
    FIXED_NOW,
    PAYER,
    RECIPIENT,
    FakeChain,
    FakeRateSource,
    make_desk,
)

from backend.chain.client import ChainError  # noqa: E402
from backend.desk import DeskError  # noqa: E402


class BuildTests(unittest.TestCase):
    def test_build_passes_exact_chain_arguments(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(len(chain.build_calls), 1)
        call = chain.build_calls[0]
        self.assertEqual(call["payer"], PAYER)
        self.assertEqual(call["desk"], DESK)
        self.assertEqual(call["recipient"], RECIPIENT)
        self.assertEqual(call["usdc"], AMOUNT_IN)
        self.assertEqual(call["cngn"], AMOUNT_OUT)
        self.assertEqual(call["rate_micro"], 1_400_000_000)
        self.assertEqual(call["nonce"], quote["quote_id"])

    def test_build_passes_the_quoted_source_rate(self):
        chain = FakeChain()
        desk = make_desk(chain, rate_source=FakeRateSource(1_500_000_000))
        quote = desk.quote(AMOUNT_IN)
        desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(chain.build_calls[0]["rate_micro"], 1_500_000_000)
        self.assertEqual(chain.build_calls[0]["cngn"], 147_000_000)

    def test_build_accepts_a_b1_quote_object(self):
        from backend.core.models import Quote

        chain = FakeChain()
        desk = make_desk(chain)
        quote = Quote(
            id="q_b1",
            payer=PAYER,
            payee_id="pay_1",
            amount_in_usdc=AMOUNT_IN,
            rate_micro=1_400_000_000,
            amount_out_cngn=AMOUNT_OUT,
            min_out_cngn=136_514_000,
            fee_usdc=2_000,
            spread_bps=200,
            expires_at=int(FIXED_NOW) + 45,
            desk=DESK,
            rate_out_micro=1_372_000_000,
        )
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(built["tx_base64"], "ZmFrZS10eA==")
        self.assertEqual(chain.build_calls[0]["nonce"], "q_b1")
        self.assertEqual(chain.build_calls[0]["usdc"], AMOUNT_IN)
        self.assertEqual(chain.build_calls[0]["cngn"], AMOUNT_OUT)

    def test_build_returns_envelope_and_quote(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(built["tx_base64"], "ZmFrZS10eA==")
        self.assertEqual(built["blockhash"][:4], "EkSn")
        self.assertEqual(built["quote"]["quote_id"], quote["quote_id"])
        self.assertEqual(built["quote"]["amount_out_cngn"], AMOUNT_OUT)

    def test_build_invalid_payer(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        for bad in ("", "not-a-key", "0OIl" * 8, None, 123):
            with self.assertRaises(DeskError, msg=repr(bad)) as ctx:
                desk.build(bad, RECIPIENT, quote)
            self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_build_invalid_recipient(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, "short", quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_payer_must_not_be_the_desk(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(DESK, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertIn("desk", ctx.exception.message)

    def test_inventory_drop_between_quote_and_build_is_refused(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        desk.inventory.cngn = AMOUNT_OUT - 1
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "DESK_INVENTORY")
        self.assertEqual(chain.build_calls, [])

    def test_build_chain_error_is_typed(self):
        chain = FakeChain()
        chain.build_error = ChainError("INSUFFICIENT_USDC", "payer has no USDC")
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_USDC")

    def test_build_simulation_failure_is_typed(self):
        chain = FakeChain()
        chain.build_error = ChainError("SIMULATION_FAILED", "simulation failed")
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "SIMULATION_FAILED")

    def test_unknown_chain_code_maps_to_chain_error(self):
        chain = FakeChain()
        chain.build_error = ChainError("SIGNING_REFUSED", "refused")
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")


class SubmitTests(unittest.TestCase):
    def test_submit_passes_sign_payer_flag(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        desk.submit(built["tx_base64"], sign_payer=True)
        self.assertEqual(chain.submit_calls[0]["sign_payer"], True)
        self.assertEqual(chain.submit_calls[0]["tx_base64"], built["tx_base64"])

    def test_submit_requires_a_transaction_string(self):
        desk = make_desk()
        for bad in ("", None, 123, b"bytes"):
            with self.assertRaises(DeskError) as ctx:
                desk.submit(bad)
            self.assertEqual(ctx.exception.code, "VALIDATION", repr(bad))

    def test_submit_result_keeps_chain_fields(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        result = desk.submit(built["tx_base64"])
        self.assertEqual(result["txid"], "5" * 88)
        self.assertEqual(result["slot"], 527_197_235)
        self.assertEqual(result["memo_hash"], "a" * 64)
        self.assertEqual(len(result["legs"]), 2)
        self.assertIn("balances", result)
        self.assertIn("inventory", result)
        self.assertIn("pnl", result)

    def test_submit_without_txid_is_unknown(self):
        chain = FakeChain()
        chain.submit_result = {"ok": True, "memo_json": {"usdc": "100000", "cngn": "1"}}
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        with self.assertRaises(DeskError) as ctx:
            desk.submit(built["tx_base64"])
        self.assertEqual(ctx.exception.code, "UNKNOWN_OUTCOME")

    def test_submit_uses_memo_amounts_when_top_level_missing(self):
        chain = FakeChain()
        chain.submit_result = {
            "ok": True,
            "txid": "7" * 88,
            "memo_json": {"usdc": str(AMOUNT_IN), "cngn": str(AMOUNT_OUT)},
        }
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        result = desk.submit(built["tx_base64"])
        self.assertEqual(result["usdc"], AMOUNT_IN)
        self.assertEqual(result["cngn"], AMOUNT_OUT)
        self.assertEqual(desk.inventory.cngn, 2_969_999_995 - AMOUNT_OUT)


if __name__ == "__main__":
    unittest.main()
