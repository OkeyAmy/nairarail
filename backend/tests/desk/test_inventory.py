"""Inventory refusal, reconciliation and P&L counters."""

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
    RECIPIENT,
    TXID,
    FakeChain,
    make_desk,
)

from backend.chain.client import ChainError  # noqa: E402
from backend.desk import DeskError, Inventory  # noqa: E402


class InventoryRefusalTests(unittest.TestCase):
    def test_quote_refused_when_one_base_unit_short(self):
        desk = make_desk(inventory_cngn=AMOUNT_OUT - 1)
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "DESK_INVENTORY")
        self.assertEqual(
            ctx.exception.detail,
            {"have_cngn": AMOUNT_OUT - 1, "need_cngn": AMOUNT_OUT},
        )

    def test_quote_allowed_at_exact_inventory_boundary(self):
        desk = make_desk(inventory_cngn=AMOUNT_OUT)
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["amount_out_cngn"], AMOUNT_OUT)

    def test_cap_checked_before_inventory(self):
        desk = make_desk(inventory_cngn=0)
        with self.assertRaises(DeskError) as ctx:
            desk.quote(9_000_000)
        self.assertEqual(ctx.exception.code, "OVER_CAP")

    def test_sync_reconciles_from_chain(self):
        chain = FakeChain(usdc=12_345, cngn=6_789)
        desk = make_desk(chain)
        snapshot = desk.sync()
        self.assertEqual(chain.balances_calls, [DESK])
        self.assertEqual(snapshot["usdc"], 12_345)
        self.assertEqual(snapshot["cngn"], 6_789)
        self.assertTrue(snapshot["updated_at"].endswith("Z"))

    def test_sync_failure_is_a_chain_error(self):
        chain = FakeChain()
        chain.balances_result = ChainError("CHAIN_ERROR", "rpc down")
        desk = make_desk(chain)
        with self.assertRaises(DeskError) as ctx:
            desk.sync()
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")

    def test_quote_refused_when_sync_finds_empty_inventory(self):
        chain = FakeChain(usdc=0, cngn=0)
        desk = make_desk(chain, inventory_cngn=0, auto_sync=True)
        desk._synced = False
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "DESK_INVENTORY")


class InventoryAccountingTests(unittest.TestCase):
    def test_apply_fill_moves_balances_and_pnl(self):
        inv = Inventory()
        inv.set_balances(5_000_000, 2_969_999_995, FIXED_NOW)
        applied = inv.apply_fill(
            usdc_in=AMOUNT_IN,
            cngn_out=AMOUNT_OUT,
            fee_usdc=2_000,
            txid=TXID,
            now=FIXED_NOW,
        )
        self.assertTrue(applied)
        self.assertEqual(inv.usdc, 5_000_000 + 100_000)
        self.assertEqual(inv.cngn, 2_969_999_995 - 137_200_000)
        self.assertEqual(inv.fills, 1)
        self.assertEqual(inv.volume_in_usdc, 100_000)
        self.assertEqual(inv.volume_out_cngn, 137_200_000)
        self.assertEqual(inv.fees_usdc, 2_000)
        self.assertEqual(inv.last_txid, TXID)

    def test_same_txid_is_not_applied_twice(self):
        inv = Inventory()
        inv.set_balances(0, 1_000_000_000, FIXED_NOW)
        first = inv.apply_fill(usdc_in=100_000, cngn_out=137_200_000, fee_usdc=2_000, txid=TXID)
        second = inv.apply_fill(usdc_in=100_000, cngn_out=137_200_000, fee_usdc=2_000, txid=TXID)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(inv.usdc, 100_000)
        self.assertEqual(inv.cngn, 1_000_000_000 - 137_200_000)
        self.assertEqual(inv.fills, 1)
        self.assertEqual(inv.volume_in_usdc, 100_000)

    def test_submit_updates_inventory(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build("2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3", RECIPIENT, quote)
        result = desk.submit(built["tx_base64"])
        self.assertTrue(result["applied"])
        self.assertEqual(result["txid"], TXID)
        self.assertEqual(result["usdc"], AMOUNT_IN)
        self.assertEqual(result["cngn"], AMOUNT_OUT)
        self.assertEqual(result["fee_usdc"], 2_000)
        self.assertEqual(result["inventory"]["usdc"], 5_100_000)
        self.assertEqual(result["inventory"]["cngn"], 2_832_799_995)
        self.assertEqual(result["pnl"]["fills"], 1)
        self.assertEqual(result["pnl"]["fees_usdc"], 2_000)

    def test_duplicate_submit_does_not_double_count(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build("2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3", RECIPIENT, quote)
        desk.submit(built["tx_base64"])
        second = desk.submit(built["tx_base64"])
        self.assertFalse(second["applied"])
        self.assertEqual(desk.inventory.fills, 1)
        self.assertEqual(desk.inventory.usdc, 5_100_000)

    def test_failed_submit_leaves_inventory_untouched(self):
        chain = FakeChain()
        chain.submit_error = ChainError("CHAIN_ERROR", "send failed")
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build("2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3", RECIPIENT, quote)
        with self.assertRaises(DeskError) as ctx:
            desk.submit(built["tx_base64"])
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")
        self.assertEqual(desk.inventory.usdc, 5_000_000)
        self.assertEqual(desk.inventory.cngn, 2_969_999_995)
        self.assertEqual(desk.inventory.fills, 0)
        self.assertEqual(desk.inventory.failed, 1)

    def test_unknown_outcome_is_counted_separately_and_never_retried(self):
        chain = FakeChain()
        chain.submit_error = ChainError(
            "UNKNOWN_OUTCOME",
            "confirmation timed out",
            {"txid": TXID, "expired": False},
        )
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build("2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3", RECIPIENT, quote)
        with self.assertRaises(DeskError) as ctx:
            desk.submit(built["tx_base64"])
        self.assertEqual(ctx.exception.code, "UNKNOWN_OUTCOME")
        self.assertEqual(ctx.exception.txid, TXID)
        self.assertEqual(ctx.exception.detail["txid"], TXID)
        self.assertEqual(ctx.exception.to_dict()["txid"], TXID)
        self.assertEqual(desk.inventory.unknown, 1)
        self.assertEqual(desk.inventory.failed, 0)
        self.assertEqual(desk.inventory.cngn, 2_969_999_995)

    def test_negative_inventory_rejected(self):
        inv = Inventory()
        with self.assertRaises(ValueError):
            inv.set_balances(-1, 0)


if __name__ == "__main__":
    unittest.main()
