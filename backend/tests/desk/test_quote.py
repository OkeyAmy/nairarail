"""Quote math, rate sourcing, caps and expiry (B2).

The rate is not owned by the desk: every quote must come from a RateSource and
the desk applies its spread. Expected values are derived by hand:

    source rate 1_400_000_000 micro NGN/USD
    rate out    = 1_400_000_000 * (10_000 - 200) / 10_000 = 1_372_000_000
    0.1 USDC    = 100_000 base units
    amount out  = 100_000 * 1_372_000_000 / 1_000_000 = 137_200_000 cNGN
    fee         = 100_000 * 200 / 10_000 = 2_000 USDC base units
    min out     = 137_200_000 * (10_000 - 50) / 10_000 = 136_514_000
"""

from __future__ import annotations

import pathlib
import sys
import unittest

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from desk_support import (  # noqa: E402
    AMOUNT_IN,
    AMOUNT_OUT,
    DESK,
    FEE_USDC,
    FIXED_NOW,
    MIN_OUT,
    PAYER,
    RATE_OUT_MICRO,
    RECIPIENT,
    SOURCE_RATE_MICRO,
    FakeRateSource,
    make_config,
    make_desk,
)

from backend.desk import DeskError, DeskService, Inventory  # noqa: E402
from backend.integrations.rates import (  # noqa: E402
    FixedRateSource,
    JupiterRateSource,
    RateUnavailable,
)

BPS = 10_000


class QuoteMathTests(unittest.TestCase):
    def setUp(self):
        self.desk = make_desk()

    def test_hand_checked_quote(self):
        quote = self.desk.quote(AMOUNT_IN)
        self.assertEqual(quote["amount_in_usdc"], 100_000)
        self.assertEqual(quote["rate_micro"], SOURCE_RATE_MICRO)
        self.assertEqual(quote["rate_micro"], 1_400_000_000)
        self.assertEqual(quote["spread_bps"], 200)
        self.assertEqual(quote["rate_out_micro"], 1_372_000_000)
        self.assertEqual(quote["rate_out_micro"], RATE_OUT_MICRO)
        self.assertEqual(quote["amount_out_cngn"], 137_200_000)
        self.assertEqual(quote["amount_out_cngn"], AMOUNT_OUT)
        self.assertEqual(quote["fee_usdc"], 2_000)
        self.assertEqual(quote["fee_usdc"], FEE_USDC)
        self.assertEqual(quote["min_out_cngn"], 136_514_000)
        self.assertEqual(quote["min_out_cngn"], MIN_OUT)
        self.assertEqual(quote["desk"], DESK)
        self.assertEqual(quote["status"], "quoted")

    def test_rate_out_is_source_rate_minus_the_spread(self):
        quote = self.desk.quote(AMOUNT_IN)
        expected = SOURCE_RATE_MICRO * (BPS - 200) // BPS
        self.assertEqual(quote["rate_out_micro"], expected)
        self.assertEqual(quote["rate_out_micro"], SOURCE_RATE_MICRO - 28_000_000)
        self.assertEqual(
            quote["amount_out_cngn"], quote["amount_in_usdc"] * expected // 1_000_000
        )

    def test_one_usdc(self):
        quote = self.desk.quote(1_000_000)
        # 1 * 1372 = 1372 NGN = 1_372_000_000 base units.
        self.assertEqual(quote["amount_out_cngn"], 1_372_000_000)
        self.assertEqual(quote["fee_usdc"], 20_000)

    def test_rounding_is_floor_and_never_invents_value(self):
        # 10_001 base units = 0.010001 USDC.
        quote = self.desk.quote(10_001)
        self.assertEqual(quote["amount_out_cngn"], 13_721_372)
        self.assertLessEqual(
            quote["amount_out_cngn"],
            quote["amount_in_usdc"] * quote["rate_out_micro"] // 1_000_000,
        )

    def test_all_amounts_and_rate_are_ints(self):
        quote = self.desk.quote(AMOUNT_IN)
        for field in (
            "amount_in_usdc",
            "amount_out_cngn",
            "min_out_cngn",
            "fee_usdc",
            "rate_micro",
            "rate_out_micro",
            "spread_bps",
            "at",
            "expires_at",
            "expires_at_epoch",
        ):
            self.assertIsInstance(quote[field], int, field)
            self.assertNotIsInstance(quote[field], bool, field)

    def test_quote_ids_are_unique(self):
        ids = {self.desk.quote(AMOUNT_IN)["quote_id"] for _ in range(20)}
        self.assertEqual(len(ids), 20)

    def test_quote_expiry_is_45_seconds(self):
        quote = self.desk.quote(AMOUNT_IN)
        self.assertEqual(quote["expires_at_epoch"], int(FIXED_NOW) + 45)
        self.assertEqual(quote["quote_expires_at"], int(FIXED_NOW) + 45)
        self.assertEqual(quote["quote_expires_at_iso"], "2027-01-15T08:00:45Z")
        self.assertEqual(quote["issued_at"], "2027-01-15T08:00:00Z")
        self.assertEqual(quote["ttl_s"], 45)

    def test_rate_provenance_is_attached(self):
        quote = self.desk.quote(AMOUNT_IN)
        self.assertEqual(quote["source"], "fake")
        self.assertEqual(quote["at"], int(FIXED_NOW))
        self.assertEqual(quote["expires_at"], int(FIXED_NOW) + 30)
        self.assertIs(quote["stale"], False)
        self.assertEqual(quote["rate"]["rate_micro"], SOURCE_RATE_MICRO)
        self.assertEqual(quote["rate"]["source"], "fake")
        self.assertEqual(quote["rate_age_s"], 0)

    def test_min_out_uses_slippage_tolerance(self):
        self.assertEqual(self.desk.quote(AMOUNT_IN)["min_out_cngn"], 136_514_000)
        # 0.5% below the quoted amount out.
        self.assertEqual(AMOUNT_OUT - MIN_OUT, 686_000)

    def test_zero_amount_refused(self):
        with self.assertRaises(DeskError) as ctx:
            self.desk.quote(0)
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_negative_amount_refused(self):
        for bad in (-1, "-1"):
            with self.assertRaises(DeskError) as ctx:
                self.desk.quote(bad)
            self.assertEqual(ctx.exception.code, "VALIDATION", bad)

    def test_float_and_bool_refused(self):
        for bad in (100_000.0, 1.5, True, False, None, "1e5", " 100"):
            with self.assertRaises(DeskError, msg=repr(bad)) as ctx:
                self.desk.quote(bad)
            self.assertEqual(ctx.exception.code, "VALIDATION", repr(bad))

    def test_below_minimum_refused(self):
        with self.assertRaises(DeskError) as ctx:
            self.desk.quote(9_999)
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(ctx.exception.detail, {"min_usdc": 10_000})

    def test_above_maximum_refused(self):
        with self.assertRaises(DeskError) as ctx:
            self.desk.quote(5_000_001)
        self.assertEqual(ctx.exception.code, "OVER_CAP")
        self.assertEqual(ctx.exception.detail, {"max_usdc": 5_000_000})

    def test_maximum_is_allowed(self):
        desk = make_desk(inventory_cngn=7_000_000_000)
        quote = desk.quote(5_000_000)
        self.assertEqual(quote["amount_in_usdc"], 5_000_000)
        self.assertEqual(quote["amount_out_cngn"], 6_860_000_000)

    def test_digit_string_accepted(self):
        quote = self.desk.quote(str(AMOUNT_IN))
        self.assertEqual(quote["amount_in_usdc"], AMOUNT_IN)


class RateSourceTests(unittest.TestCase):
    """The rate comes from the source, never from a constant in the desk."""

    def test_a_different_source_rate_changes_the_quote(self):
        desk = make_desk(rate_source=FakeRateSource(1_500_000_000))
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_micro"], 1_500_000_000)
        self.assertEqual(quote["rate_out_micro"], 1_470_000_000)
        self.assertEqual(quote["amount_out_cngn"], 147_000_000)

    def test_zero_spread_passes_the_source_rate_through(self):
        desk = make_desk(rate_source=FakeRateSource(1_250_000_000), spread_bps=0)
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_out_micro"], 1_250_000_000)
        self.assertEqual(quote["amount_out_cngn"], 125_000_000)
        self.assertEqual(quote["fee_usdc"], 0)

    def test_large_spread_is_applied_in_basis_points(self):
        desk = make_desk(rate_source=FakeRateSource(1_400_000_000), spread_bps=500)
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_out_micro"], 1_330_000_000)
        self.assertEqual(quote["amount_out_cngn"], 133_000_000)

    def test_stale_rate_refuses_the_quote(self):
        desk = make_desk(rate_source=FakeRateSource(stale=True))
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")
        self.assertIs(ctx.exception.detail["stale"], True)

    def test_rate_source_failure_refuses_the_quote(self):
        source = FakeRateSource(error=RateUnavailable("upstream down", reason="upstream"))
        desk = make_desk(rate_source=source)
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")
        self.assertEqual(ctx.exception.detail["reason"], "upstream")

    def test_rate_older_than_max_age_refuses_the_quote(self):
        desk = make_desk(
            rate_source=FakeRateSource(at=int(FIXED_NOW) - 301, ttl_s=400)
        )
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")
        self.assertEqual(ctx.exception.detail["max_rate_age_s"], 300)
        self.assertGreater(ctx.exception.detail["age_s"], 300)

    def test_rate_inside_max_age_is_usable(self):
        desk = make_desk(rate_source=FakeRateSource(at=int(FIXED_NOW) - 10))
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_age_s"], 10)

    def test_expired_rate_observation_refuses_the_quote(self):
        desk = make_desk(rate_source=FakeRateSource(ttl_s=0))
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")

    def test_source_tampering_with_zero_rate_refuses(self):
        desk = make_desk(rate_source=FakeRateSource(0))
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")

    def test_rate_source_is_called_on_every_quote(self):
        source = FakeRateSource()
        desk = make_desk(rate_source=source)
        desk.quote(AMOUNT_IN)
        desk.quote(AMOUNT_IN)
        self.assertEqual(source.calls, 2)

    def test_state_reports_the_last_rate(self):
        desk = make_desk(rate_source=FakeRateSource(1_450_000_000))
        desk.quote(AMOUNT_IN)
        state = desk.state()
        self.assertEqual(state["rate_micro"], 1_450_000_000)
        self.assertEqual(state["rate_out_micro"], 1_421_000_000)
        self.assertEqual(state["rate_source"], "fake")

    def test_fixed_source_from_env_is_the_only_1400_fallback(self):
        source = FixedRateSource.from_env({"NR_RATE_NGN_PER_USD": "1400"})
        self.assertEqual(source.get_rate().rate_micro, 1_400_000_000)
        self.assertEqual(source.get_rate().source, "fixed")

    def test_jupiter_source_quotes_through_the_desk(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(
                200,
                json={
                    "inAmount": "10000000",
                    "outAmount": "14300000000",
                    "priceImpactPct": "0.001",
                },
            )

        clock = lambda: FIXED_NOW  # noqa: E731
        source = JupiterRateSource(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            clock=clock,
        )
        desk = make_desk(rate_source=source)
        quote = desk.quote(AMOUNT_IN)
        # 1430 NGN/USD from the mock; desk spread 200 bps -> 1401.4 NGN/USD.
        self.assertEqual(quote["rate_micro"], 1_430_000_000)
        self.assertEqual(quote["rate_out_micro"], 1_401_400_000)
        self.assertEqual(quote["source"], "jupiter")
        self.assertEqual(quote["amount_out_cngn"], 140_140_000)
        self.assertEqual(len(calls), 1)
        self.assertIn("inputMint=EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", calls[0])
        self.assertIn("outputMint=3jiqwBQVRC5zRwHyqvnkQurebJ5RNxg3F5fXMwaxgkv8", calls[0])

    def test_jupiter_source_without_a_route_refuses_the_quote(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"error": "NO_ROUTES_FOUND"})

        source = JupiterRateSource(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            clock=lambda: FIXED_NOW,
            max_stale_seconds=300,
        )
        desk = make_desk(rate_source=source)
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")
        self.assertEqual(ctx.exception.detail["reason"], "no_route")

    def test_env_selects_jupiter_without_network(self):
        from backend.integrations.rates import rate_source_from_env

        source = rate_source_from_env({"NR_RATE_SOURCE": "jupiter"})
        self.assertIsInstance(source, JupiterRateSource)
        self.assertEqual(source.name, "jupiter")

    def test_e2e_jupiter_rate_math(self):
        # 1_428_478_368 micro NGN/USD was the live Jupiter rate in the e2e.
        source_rate = 1_428_478_368
        desk = make_desk(rate_source=FakeRateSource(source_rate, source="jupiter"))
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_micro"], 1_428_478_368)
        self.assertEqual(quote["rate_out_micro"], 1_399_908_800)
        self.assertEqual(quote["amount_out_cngn"], 139_990_880)
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(desk.chain.build_calls[0]["rate_micro"], 1_428_478_368)
        self.assertIn("rate_micro", built["quote"])

    def test_constructor_honours_jupiter_from_b1_config(self):
        from backend.config import Config

        cfg = Config(rate_source="jupiter")
        desk = DeskService(
            FakeChainForConfig(),
            cfg,
            inventory=Inventory(),
            clock=lambda: FIXED_NOW,
        )
        self.assertIsInstance(desk.rate_source, JupiterRateSource)
        self.assertIsNone(desk.rate_source.fallback)
        self.assertEqual(desk.rate_source.name, "jupiter")

    def test_constructor_honours_env_jupiter(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"NR_RATE_SOURCE": "jupiter"}, clear=False):
            desk = DeskService(
                FakeChainForConfig(),
                inventory=Inventory(),
                clock=lambda: FIXED_NOW,
            )
        self.assertIsInstance(desk.rate_source, JupiterRateSource)
        self.assertIsNone(desk.rate_source.fallback)

    def test_constructor_honours_env_fixed(self):
        import os
        from unittest.mock import patch

        with patch.dict(
            os.environ,
            {"NR_RATE_SOURCE": "fixed", "NR_RATE_NGN_PER_USD": "1400"},
            clear=False,
        ):
            desk = DeskService(
                FakeChainForConfig(),
                inventory=Inventory(),
                clock=lambda: FIXED_NOW,
            )
        self.assertIsInstance(desk.rate_source, FixedRateSource)
        self.assertEqual(desk.rate_source.get_rate().rate_micro, 1_400_000_000)

    def test_stale_jupiter_rate_is_refused_not_quoted_at_fixed(self):
        clock = [int(FIXED_NOW)]
        state = {"fail": False}

        def handler(request: httpx.Request) -> httpx.Response:
            if state["fail"]:
                return httpx.Response(500, text="jupiter down")
            return httpx.Response(
                200,
                json={"inAmount": "10000000", "outAmount": "14284783680"},
            )

        source = JupiterRateSource(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            clock=lambda: clock[0],
            max_stale_seconds=300,
            fallback=None,
        )
        inventory = Inventory()
        inventory.set_balances(5_000_000, 2_969_999_995, FIXED_NOW)
        desk = DeskService(
            FakeChainForConfig(),
            make_config(),
            rate_source=source,
            inventory=inventory,
            clock=lambda: float(clock[0]),
        )
        desk._synced = True

        first = desk.quote(AMOUNT_IN)
        self.assertEqual(first["rate_micro"], 1_428_478_368)
        self.assertEqual(first["source"], "jupiter")

        clock[0] += 31  # past the quote TTL of the source
        state["fail"] = True
        with self.assertRaises(DeskError) as ctx:
            desk.quote(AMOUNT_IN)
        self.assertEqual(ctx.exception.code, "RATE_UNAVAILABLE")
        self.assertNotEqual(ctx.exception.detail.get("rate_micro"), 1_400_000_000)


class ConfigTests(unittest.TestCase):
    def test_invalid_config_rejected(self):
        with self.assertRaises(DeskError):
            make_config(spread_bps=10_000)
        with self.assertRaises(DeskError):
            make_config(min_usdc=6_000_000, max_usdc=5_000_000)
        with self.assertRaises(DeskError):
            make_config(quote_ttl_s=0)
        with self.assertRaises(DeskError):
            make_config(max_rate_age_s=-1)

    def test_desk_config_has_no_rate_field(self):
        from backend.desk import DeskConfig

        self.assertNotIn("rate_micro", DeskConfig.__dataclass_fields__)

    def test_from_config_adapts_b1_config(self):
        from types import SimpleNamespace

        from backend.desk import DeskConfig

        cfg = DeskConfig.from_config(
            SimpleNamespace(
                spread_bps=150,
                max_payout_usdc=2_000_000,
                quote_ttl_seconds=30,
                rate_max_stale_s=60,
                desk_wallet=DESK,
                rate_micro=1_400_000_000,
            )
        )
        self.assertEqual(cfg.spread_bps, 150)
        self.assertEqual(cfg.max_usdc, 2_000_000)
        self.assertEqual(cfg.quote_ttl_s, 30)
        self.assertEqual(cfg.max_rate_age_s, 60)

    def test_constructing_from_a_config_object_builds_its_rate_source(self):
        from types import SimpleNamespace

        cfg = SimpleNamespace(
            spread_bps=200,
            max_payout_usdc=5_000_000,
            quote_ttl_seconds=45,
            rate_max_stale_s=300,
            rate_source="fixed",
            rate_ttl_s=30,
            rate_ngn_per_usd=1400,
            desk_wallet=DESK,
            usdc_mint="4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU",
            cngn_mint="HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg",
        )
        inventory = Inventory()
        inventory.set_balances(5_000_000, 2_969_999_995, FIXED_NOW)
        desk = DeskService(FakeChainForConfig(), cfg, inventory=inventory, clock=lambda: FIXED_NOW)
        desk._synced = True
        quote = desk.quote(AMOUNT_IN)
        self.assertEqual(quote["rate_micro"], 1_400_000_000)
        self.assertEqual(quote["source"], "fixed")


class FakeChainForConfig:
    def balances(self, wallet):
        return {"usdc": 5_000_000, "cngn": 2_969_999_995}

    def build_fill(self, **kwargs):  # pragma: no cover - not used here
        raise AssertionError("not used")


if __name__ == "__main__":
    unittest.main()
