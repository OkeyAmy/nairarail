"""Quote expiry and quote binding: a stale or altered quote must not fill."""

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
    make_config,
    make_desk,
)

from backend.desk import DeskError, DeskService, Inventory  # noqa: E402


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def desk_with_clock(chain=None, inventory_cngn=2_969_999_995):
    chain = chain or FakeChain()
    clock = Clock(FIXED_NOW)
    inventory = Inventory()
    inventory.set_balances(5_000_000, inventory_cngn, FIXED_NOW)
    desk = DeskService(
        chain,
        make_config(),
        rate_source=FakeRateSource(clock=clock),
        inventory=inventory,
        clock=clock,
    )
    desk._synced = True
    return desk, clock


class ExpiryTests(unittest.TestCase):
    def test_build_just_before_expiry(self):
        desk, clock = desk_with_clock()
        quote = desk.quote(AMOUNT_IN)
        clock.now = FIXED_NOW + 44
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(built["tx_base64"], "ZmFrZS10eA==")

    def test_build_at_expiry_is_refused(self):
        desk, clock = desk_with_clock()
        quote = desk.quote(AMOUNT_IN)
        clock.now = FIXED_NOW + 45
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "QUOTE_EXPIRED")
        self.assertEqual(ctx.exception.detail["expires_at_epoch"], int(FIXED_NOW) + 45)

    def test_build_after_expiry_is_refused(self):
        desk, clock = desk_with_clock()
        quote = desk.quote(AMOUNT_IN)
        clock.now = FIXED_NOW + 3_600
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "QUOTE_EXPIRED")

    def test_source_rate_change_does_not_reprice_an_open_quote(self):
        # A firm quote is honoured for its 45 s window; the spread covers the
        # band. Changing the source does not silently reprice it.
        desk = make_desk(rate_source=FakeRateSource(1_400_000_000))
        quote = desk.quote(AMOUNT_IN)
        desk.rate_source.rate_micro = 1_500_000_000
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(built["tx_base64"], "ZmFrZS10eA==")
        self.assertEqual(desk.chain.build_calls[0]["rate_micro"], 1_400_000_000)
        self.assertEqual(desk.chain.build_calls[0]["cngn"], AMOUNT_OUT)

    def test_quote_without_expiry_is_rejected(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        del quote["expires_at_epoch"]
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_tampered_amount_out_is_rejected(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        quote["amount_out_cngn"] = AMOUNT_OUT + 1
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(ctx.exception.detail, {"quote": AMOUNT_OUT + 1, "expected": AMOUNT_OUT})

    def test_tampered_amount_in_is_rejected(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        quote["amount_in_usdc"] = 1_000_000
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_quote_from_another_desk_is_rejected(self):
        desk = make_desk()
        quote = desk.quote(AMOUNT_IN)
        quote["desk"] = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_expired_quote_does_not_call_the_chain(self):
        chain = FakeChain()
        desk, clock = desk_with_clock(chain)
        quote = desk.quote(AMOUNT_IN)
        clock.now = FIXED_NOW + 46
        with self.assertRaises(DeskError):
            desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(chain.build_calls, [])


if __name__ == "__main__":
    unittest.main()
