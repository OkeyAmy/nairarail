"""Pause semantics: no new quotes or builds; in-flight fills can still settle."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from desk_support import (  # noqa: E402
    AMOUNT_IN,
    DESK,
    FIXED_NOW,
    PAYER,
    RECIPIENT,
    FakeChain,
    FakeRateSource,
    make_config,
    make_desk,
)

from backend.desk import DeskError, DeskService, Inventory  # noqa: E402


class PauseTests(unittest.TestCase):
    def test_paused_at_construction_refuses_quote(self):
        desk = make_desk(paused=True)
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "DESK_PAUSED")

    def test_pause_after_quote_refuses_build(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        self.assertTrue(desk.pause())
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "DESK_PAUSED")

    def test_resume_allows_quoting_and_building_again(self):
        desk = make_desk()
        desk.pause()
        desk.resume()
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertIn("tx_base64", built)

    def test_paused_desk_refuses_quote_before_touching_inventory(self):
        chain = FakeChain()
        desk = make_desk(chain, paused=True)
        with self.assertRaises(DeskError):
            desk.quote(AMOUNT_IN)
        self.assertEqual(chain.balances_calls, [])

    def test_submit_is_allowed_while_paused(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        desk.pause()
        result = desk.submit(built["tx_base64"])
        self.assertTrue(result["applied"])
        self.assertEqual(result["inventory"]["usdc"], 5_100_000)

    def test_state_reports_pause(self):
        desk = make_desk()
        self.assertFalse(desk.state()["paused"])
        desk.pause()
        self.assertTrue(desk.state()["paused"])

    def test_paused_env_is_honoured(self):
        cfg = make_config(paused=True)
        inventory = Inventory()
        inventory.set_balances(5_000_000, 2_969_999_995)
        desk = DeskService(
            FakeChain(),
            cfg,
            rate_source=FakeRateSource(),
            inventory=inventory,
            clock=lambda: FIXED_NOW,
        )
        desk._synced = True
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "DESK_PAUSED")


if __name__ == "__main__":
    unittest.main()
