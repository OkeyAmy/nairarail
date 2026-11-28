"""Rate source tests: fixed, Jupiter parse, cache, stale fallback, timeout."""

from __future__ import annotations

import logging
from decimal import Decimal

import httpx
import pytest

from backend.config import Config
from backend.integrations.rates import (
    MAINNET_CNGN_MINT,
    MAINNET_USDC_MINT,
    FixedRateSource,
    JupiterRateSource,
    RateQuote,
    RateSource,
    RateUnavailable,
    ngn_per_usd_micro,
    rate_source_from_config,
    rate_source_from_env,
)

AT = 1_700_000_000


class Clock:
    def __init__(self, now: int = AT) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += seconds


GOOD = {
    "inAmount": "10000000",
    "outAmount": "14284780000",
    "priceImpactPct": "0.01",
    "routePlan": [{"swapInfo": {"label": "Whirlpool"}}],
}


def jupiter(handler, clock, **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return JupiterRateSource(client=client, clock=clock, **kwargs)


# -- fixed ------------------------------------------------------------------
def test_fixed_rate_from_config_is_integer_micro():
    config = Config(rate_ngn_per_usd=1400)
    source = FixedRateSource.from_config(config, clock=Clock())

    quote = source.get_rate()

    assert quote.rate_micro == 1_400_000_000
    assert isinstance(quote.rate_micro, int)
    assert quote.source == "fixed"
    assert quote.stale is False
    assert quote.expires_at == quote.at + 30
    assert quote.is_fresh(quote.at + 1)


def test_fixed_rate_from_env_reads_whole_naira():
    source = FixedRateSource.from_env({"NR_RATE_NGN_PER_USD": "1500"}, clock=Clock())
    assert source.get_rate().rate_micro == 1_500_000_000


def test_fixed_rate_from_env_defaults_to_1400():
    assert FixedRateSource.from_env({}, clock=Clock()).get_rate().rate_micro == (
        1_400_000_000
    )


def test_fixed_rate_rejects_non_integer_micro():
    with pytest.raises(ValueError):
        FixedRateSource(1_400_000_000.0)  # float money is forbidden
    with pytest.raises(ValueError):
        FixedRateSource(0)


def test_ngn_per_usd_micro():
    assert ngn_per_usd_micro(1400) == 1_400_000_000
    with pytest.raises(ValueError):
        ngn_per_usd_micro(True)


def test_fixed_source_is_a_rate_source():
    assert isinstance(FixedRateSource(1_400_000_000), RateSource)


# -- jupiter parse ----------------------------------------------------------
def test_jupiter_parses_out_amount_into_integer_micro_rate():
    calls: list[httpx.Request] = []
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=GOOD)

    quote = jupiter(handler, clock).get_rate()

    assert quote.rate_micro == 1_428_478_000
    assert quote.source == "jupiter"
    assert quote.in_amount == 10_000_000
    assert quote.out_amount == 14_284_780_000
    assert quote.price_impact_pct == Decimal("0.01")
    assert quote.at == AT
    assert quote.expires_at == AT + 30
    assert quote.stale is False
    assert quote.is_fresh(AT + 29)

    assert len(calls) == 1
    assert calls[0].method == "GET"
    params = calls[0].url.params
    assert params["inputMint"] == MAINNET_USDC_MINT
    assert params["outputMint"] == MAINNET_CNGN_MINT
    assert params["amount"] == "10000000"
    assert params["slippageBps"] == "50"


def test_jupiter_uses_in_amount_from_response_when_present():
    clock = Clock()

    def handler(request):
        return httpx.Response(
            200, json={"inAmount": "4000000", "outAmount": "5600000000"}
        )

    quote = jupiter(handler, clock).get_rate()
    # 5,600 cNGN out for 4 USDC in = 1,400 NGN/USD.
    assert quote.rate_micro == 1_400_000_000
    assert quote.in_amount == 4_000_000


def test_jupiter_missing_price_impact_is_none():
    def handler(request):
        return httpx.Response(200, json={"outAmount": "14284780000"})

    quote = jupiter(handler, Clock()).get_rate()
    assert quote.price_impact_pct is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"outAmount": "abc"},
        {"outAmount": "0"},
        {"outAmount": "-1"},
        {"errorCode": "NO_ROUTES_FOUND"},
    ],
)
def test_jupiter_rejects_malformed_payloads(payload):
    def handler(request):
        return httpx.Response(200, json=payload)

    with pytest.raises(RateUnavailable):
        jupiter(handler, Clock()).get_rate()


def test_jupiter_maps_no_route_reason():
    def handler(request):
        return httpx.Response(200, json={"errorCode": "NO_ROUTES_FOUND"})

    with pytest.raises(RateUnavailable) as excinfo:
        jupiter(handler, Clock()).get_rate()
    assert excinfo.value.reason == "no_route"


def test_jupiter_non_200_is_unavailable():
    def handler(request):
        return httpx.Response(503, text="upstream down")

    with pytest.raises(RateUnavailable) as excinfo:
        jupiter(handler, Clock()).get_rate()
    assert excinfo.value.reason == "http_status"
    assert excinfo.value.detail["status"] == 503


# -- cache ------------------------------------------------------------------
def test_jupiter_cache_serves_until_ttl_then_refreshes():
    calls = 0
    clock = Clock()

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=GOOD)

    source = jupiter(handler, clock, ttl_seconds=30)
    first = source.get_rate()
    clock.advance(29)
    second = source.get_rate()

    assert calls == 1
    assert second is first

    clock.advance(2)  # now AT + 31, past expiry
    third = source.get_rate()
    assert calls == 2
    assert third.at == AT + 31


# -- stale fallback ---------------------------------------------------------
def test_jupiter_serves_last_good_rate_as_stale():
    fail = False
    clock = Clock()

    def handler(request):
        if fail:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=GOOD)

    source = jupiter(handler, clock)
    good = source.get_rate()

    fail = True
    clock.advance(31)
    stale = source.get_rate()

    assert stale.stale is True
    assert stale.rate_micro == good.rate_micro
    assert stale.at == good.at
    assert stale.is_fresh(clock.now) is False


def test_jupiter_timeout_marks_stale_after_good_rate():
    fail = False
    clock = Clock()

    def handler(request):
        if fail:
            raise httpx.ConnectTimeout("slow", request=request)
        return httpx.Response(200, json=GOOD)

    source = jupiter(handler, clock)
    good = source.get_rate()

    fail = True
    clock.advance(31)
    stale = source.get_rate()

    assert stale.stale is True
    assert stale.rate_micro == good.rate_micro


def test_jupiter_timeout_without_last_good_raises():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(RateUnavailable) as excinfo:
        jupiter(handler, Clock()).get_rate()
    assert excinfo.value.reason == "timeout"


def test_jupiter_refuses_stale_beyond_max_stale_window():
    fail = False
    clock = Clock()

    def handler(request):
        if fail:
            return httpx.Response(500)
        return httpx.Response(200, json=GOOD)

    source = jupiter(handler, clock, max_stale_seconds=60)
    source.get_rate()

    fail = True
    clock.advance(61)
    with pytest.raises(RateUnavailable):
        source.get_rate()


def test_jupiter_cold_start_falls_back_to_fixed_rate():
    clock = Clock()
    fallback = FixedRateSource(1_400_000_000, clock=clock)

    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    source = jupiter(handler, clock, fallback=fallback)
    quote = source.get_rate()

    assert quote.stale is True
    assert quote.rate_micro == 1_400_000_000
    assert quote.source == "jupiter:fallback:fixed"


def test_jupiter_never_uses_float_for_rate():
    def handler(request):
        return httpx.Response(200, json=GOOD)

    quote = jupiter(handler, Clock()).get_rate()
    assert type(quote.rate_micro) is int
    assert quote.to_dict()["price_impact_pct"] == "0.01"


# -- quote value object -----------------------------------------------------
def test_rate_quote_validates_money_fields():
    with pytest.raises(ValueError):
        RateQuote(0, "fixed", AT, AT + 30)
    with pytest.raises(ValueError):
        RateQuote(1_400_000_000, "", AT, AT + 30)
    with pytest.raises(ValueError):
        RateQuote(1_400_000_000, "fixed", AT + 30, AT)


# -- factories --------------------------------------------------------------
def test_rate_source_factory_defaults_to_fixed():
    source = rate_source_from_env({}, clock=Clock())
    assert isinstance(source, FixedRateSource)
    assert source.get_rate().rate_micro == 1_400_000_000


def test_rate_source_factory_builds_jupiter_with_fallback():
    source = rate_source_from_env(
        {
            "NR_RATE_SOURCE": "jupiter",
            "NR_RATE_TTL_S": "45",
            "NR_RATE_TIMEOUT_S": "2.5",
            "NR_RATE_PROBE_USDC": "20000000",
            "NR_RATE_NGN_PER_USD": "1450",
        },
        clock=Clock(),
    )
    assert isinstance(source, JupiterRateSource)
    assert source.ttl_seconds == 45
    assert source.timeout == 2.5
    assert source.probe_amount == 20_000_000
    assert isinstance(source.fallback, FixedRateSource)
    assert source.fallback.rate_micro == 1_450_000_000


def test_rate_source_factory_rejects_unknown_source():
    with pytest.raises(ValueError):
        rate_source_from_env({"NR_RATE_SOURCE": "binance"}, clock=Clock())


def test_rate_source_from_config_seeds_fixed_rate():
    config = Config(rate_ngn_per_usd=1550)
    source = rate_source_from_config(config, {}, clock=Clock())
    assert source.get_rate().rate_micro == 1_550_000_000


def test_jupiter_warns_on_stale(caplog):
    logger = logging.getLogger("test.rates")
    fail = False
    clock = Clock()

    def handler(request):
        return httpx.Response(500) if fail else httpx.Response(200, json=GOOD)

    source = jupiter(handler, clock, logger=logger)
    source.get_rate()
    fail = True
    clock.advance(31)

    with caplog.at_level(logging.WARNING, logger="test.rates"):
        source.get_rate()
    assert any(
        "serving last good rate" in record.getMessage()
        for record in caplog.records
    )
