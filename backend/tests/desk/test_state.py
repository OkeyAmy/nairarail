"""DeskState shape and live policy updates."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from desk_support import DESK, FIXED_NOW, make_desk  # noqa: E402

from backend.desk import DeskError  # noqa: E402

REQUIRED = {
    "usdc",
    "cngn",
    "rate_micro",
    "spread_bps",
    "max_usdc",
    "paused",
    "updated_at",
}


class StateTests(unittest.TestCase):
    def test_state_has_the_contract_fields(self):
        state = make_desk().state()
        self.assertTrue(REQUIRED.issubset(state))
        self.assertEqual(state["desk"], DESK)
        self.assertEqual(state["usdc"], 5_000_000)
        self.assertEqual(state["cngn"], 2_969_999_995)
        self.assertEqual(state["rate_micro"], 1_400_000_000)
        self.assertEqual(state["spread_bps"], 200)
        self.assertEqual(state["max_usdc"], 5_000_000)
        self.assertIs(state["paused"], False)
        self.assertIsInstance(state["usdc"], int)
        self.assertNotIsInstance(state["usdc"], bool)
        self.assertTrue(state["updated_at"].endswith("Z"))
        self.assertEqual(state["inventory"], {"usdc": 5_000_000, "cngn": 2_969_999_995})

    def test_state_updated_at_tracks_inventory(self):
        desk = make_desk()
        desk.inventory.set_balances(1, 2, FIXED_NOW)
        self.assertEqual(desk.state()["updated_at"], "2027-01-15T08:00:00Z")

    def test_configure_changes_spread_and_cap(self):
        desk = make_desk(inventory_cngn=10_000_000_000)
        desk.configure(spread_bps=500, max_usdc=7_000_000)
        state = desk.state()
        self.assertEqual(state["spread_bps"], 500)
        self.assertEqual(state["max_usdc"], 7_000_000)
        quote = desk.quote(6_000_000)
        self.assertEqual(quote["spread_bps"], 500)
        self.assertEqual(quote["rate_out_micro"], 1_330_000_000)

    def test_configure_cannot_set_the_rate(self):
        desk = make_desk()
        with self.assertRaises(DeskError) as ctx:
            desk.configure(rate_micro=1_500_000_000)
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(desk.state()["rate_micro"], 1_400_000_000)

    def test_configure_rejects_invalid_policy(self):
        desk = make_desk()
        with self.assertRaises(DeskError):
            desk.configure(spread_bps=20_000)
        self.assertEqual(desk.state()["spread_bps"], 200)

    def test_pnl_is_integer_only(self):
        desk = make_desk()
        pnl = desk.state()["pnl"]
        for field in ("fills", "failed", "unknown", "volume_in_usdc", "volume_out_cngn", "fees_usdc"):
            self.assertIsInstance(pnl[field], int, field)


if __name__ == "__main__":
    unittest.main()
