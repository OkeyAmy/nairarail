"""Redemption boundary tests: disabled provider and the issuer skeleton."""

from __future__ import annotations

import pytest

from backend.integrations.redemption import (
    COMING_SOON_EXPLANATION,
    NOT_CONFIGURED,
    REDEMPTION_COMING_SOON,
    VALIDATION,
    BankAccount,
    DisabledProvider,
    IssuerProvider,
    RedemptionError,
    RedemptionProvider,
    RedemptionQuote,
    RedemptionUnavailable,
    ngn_kobo_for,
    redemption_provider_from_env,
)

BANK = BankAccount("044", "0123456789", "Ada Okafor")


def test_disabled_quote_returns_coming_soon_with_issuer_explanation():
    provider = DisabledProvider()

    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.quote(5_000_000_000)

    error = excinfo.value
    assert error.code == REDEMPTION_COMING_SOON
    assert error.message == COMING_SOON_EXPLANATION
    assert "merchant account" in error.message
    assert "KYC" in error.message
    assert "NUBAN" in error.message
    assert error.detail["provider"] == "disabled"
    assert error.to_payload()["ok"] is False


def test_disabled_redeem_never_fakes_a_payout():
    provider = DisabledProvider()

    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.redeem(1_000_000, BANK)

    assert excinfo.value.code == REDEMPTION_COMING_SOON
    assert excinfo.value.detail["action"] == "redeem"
    assert "API key" in " ".join(excinfo.value.detail["required"])


def test_disabled_status_returns_coming_soon():
    provider = DisabledProvider()
    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.status("red_1")
    assert excinfo.value.code == REDEMPTION_COMING_SOON
    assert excinfo.value.detail["redemption_id"] == "red_1"


def test_disabled_provider_rejects_bad_amounts_before_refusing():
    provider = DisabledProvider()
    with pytest.raises(RedemptionError) as excinfo:
        provider.quote(0)
    assert excinfo.value.code == VALIDATION
    with pytest.raises(RedemptionError):
        provider.redeem(1_000_000, "not-a-bank")


def test_issuer_without_key_is_not_configured():
    provider = IssuerProvider(environ={})

    assert provider.configured is False
    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.quote(1_000_000)

    assert excinfo.value.code == NOT_CONFIGURED
    assert excinfo.value.detail["reason"] == "missing_api_key"
    assert "NR_CNGN_ISSUER_API_KEY" in excinfo.value.message


def test_issuer_with_key_but_no_kyc_is_not_configured():
    provider = IssuerProvider("cngn_test_abc", environ={}, merchant_verified=True)

    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.redeem(1_000_000, BANK)

    assert excinfo.value.code == NOT_CONFIGURED
    assert excinfo.value.detail["reason"] == "kyc_not_verified"


def test_issuer_with_key_and_kyc_still_refuses_to_simulate():
    provider = IssuerProvider(
        "cngn_test_abc",
        environ={},
        merchant_verified=True,
        kyc_verified=True,
    )

    assert provider.configured is True
    assert provider.available is False
    with pytest.raises(RedemptionUnavailable) as excinfo:
        provider.quote(1_000_000)

    assert excinfo.value.code == NOT_CONFIGURED
    assert excinfo.value.detail["reason"] == "adapter_not_implemented"
    assert "will not simulate" in excinfo.value.message


def test_issuer_repr_never_leaks_the_key():
    provider = IssuerProvider("cngn_live_supersecret", environ={})
    assert "supersecret" not in repr(provider)
    assert "api_key=set" in repr(provider)


def test_issuer_documents_the_endpoints():
    provider = IssuerProvider(environ={})
    endpoints = provider.endpoints()

    assert endpoints["redeem"] == "https://api.cngn.co/v1/api/redeemAsset"
    assert endpoints["banks"] == "https://api.cngn.co/v1/api/banks"
    assert endpoints["networks"] == "https://api.cngn.co/v1/api/networks"


def test_issuer_validates_bank_before_any_network_call():
    provider = IssuerProvider(environ={})
    with pytest.raises(RedemptionError) as excinfo:
        provider.redeem(1_000_000, BankAccount("044", "123"))
    assert excinfo.value.code == VALIDATION


def test_bank_account_validation():
    with pytest.raises(RedemptionError):
        BankAccount("44", "0123456789")
    with pytest.raises(RedemptionError):
        BankAccount("044", "01234567890")
    with pytest.raises(RedemptionError):
        BankAccount("0a4", "0123456789")

    assert BANK.masked()["account_number"] == "******6789"
    assert BANK.to_dict() == {
        "bank_code": "044",
        "account_number": "0123456789",
        "account_name": "Ada Okafor",
    }


def test_ngn_kobo_for_floors_cngn_to_two_decimals():
    assert ngn_kobo_for(1_234_560_000) == 123_456  # 1,234.56 NGN
    assert ngn_kobo_for(0) == 0
    assert ngn_kobo_for(9_999) == 0  # below one kobo
    with pytest.raises(RedemptionError):
        ngn_kobo_for(-1)
    with pytest.raises(RedemptionError):
        ngn_kobo_for(True)


def test_redemption_quote_math_and_payload():
    quote = RedemptionQuote(
        amount_cngn=5_000_000_000,
        fee_cngn=0,
        ngn_kobo=500_000,
        rate_micro=1_000_000,
        provider="test",
        at=1_700_000_000,
        expires_at=1_700_000_060,
        bank=BANK,
    )

    assert quote.net_cngn == 5_000_000_000
    payload = quote.to_dict()
    assert payload["ngn_kobo"] == 500_000
    assert payload["bank"]["account_number"] == "0123456789"


def test_both_providers_satisfy_the_protocol():
    assert isinstance(DisabledProvider(), RedemptionProvider)
    assert isinstance(IssuerProvider(environ={}), RedemptionProvider)


def test_provider_factory_defaults_to_disabled():
    assert isinstance(redemption_provider_from_env({}), DisabledProvider)


def test_provider_factory_can_select_issuer():
    provider = redemption_provider_from_env(
        {"NR_REDEMPTION_PROVIDER": "issuer", "NR_CNGN_ISSUER_API_KEY": "k"}
    )
    assert isinstance(provider, IssuerProvider)
    assert provider.configured is False  # key alone is not enough


def test_provider_factory_rejects_unknown():
    with pytest.raises(ValueError):
        redemption_provider_from_env({"NR_REDEMPTION_PROVIDER": "stripe"})
