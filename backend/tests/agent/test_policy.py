"""Unit tests for the agent's pre-flight policy.

The policy is a pre-check; these tests pin the exact reasons the journal will
show. The on-chain guard is tested elsewhere (B4).
"""

from __future__ import annotations

from types import SimpleNamespace

from backend.agent import policy
from backend.core.models import Rule

from agent_fakes import DESK, NOW, PAYEE_WALLET, PAYER


def make_rule(**overrides):
    values = dict(
        id="rule_1",
        payer=PAYER,
        per_payout_cap_usdc=1_000_000,
        weekly_cap_usdc=5_000_000,
        min_rate_micro=1_390_000_000,
        approval_threshold_usdc=0,
        payee_allowlist=["payee_1"],
        expires_at=NOW + 86_400,
        version=1,
        active=True,
    )
    values.update(overrides)
    return Rule(**values)


def make_payee(**overrides):
    values = dict(
        id="payee_1",
        name="Ada",
        wallet=PAYEE_WALLET,
        allowlisted=True,
        payer=PAYER,
        created_at="2026-01-01T00:00:00Z",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def make_config(**overrides):
    values = dict(
        max_payout_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
        desk_wallet=DESK,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def quote(**overrides):
    values = dict(
        quote_id="q_1",
        desk=DESK,
        amount_in_usdc=100_000,
        amount_out_cngn=137_200_000,
        min_out_cngn=136_514_000,
        rate_micro=1_400_000_000,
    )
    values.update(overrides)
    return values


def check(**overrides):
    values = dict(
        rule=make_rule(),
        payee=make_payee(),
        amount_in_usdc=100_000,
        quote=quote(),
        spent_week_usdc=0,
        config=make_config(),
        now=NOW,
    )
    values.update(overrides)
    return policy.evaluate(**values)


def test_within_rules_is_allowed():
    decision = check()
    assert decision.allowed is True
    assert decision.reason == policy.REASON_ALLOWED
    assert decision.detail["per_payout_cap_usdc"] == 1_000_000


def test_platform_ceiling_is_a_minimum_not_a_default():
    decision = check(
        rule=make_rule(per_payout_cap_usdc=10_000_000),
        amount_in_usdc=6_000_000,
        quote=quote(amount_in_usdc=6_000_000, amount_out_cngn=8_232_000_000),
        config=make_config(max_payout_usdc=5_000_000),
    )
    assert decision.allowed is False
    assert decision.reason == policy.REASON_OVER_CAP
    assert decision.detail["cap_usdc"] == 5_000_000
    assert decision.detail["cap_type"] == "per_payout"


def test_weekly_cap_uses_min_rule_platform_and_prior_spend():
    decision = check(
        spent_week_usdc=4_950_000,
        config=make_config(weekly_cap_usdc=20_000_000),
        rule=make_rule(weekly_cap_usdc=5_000_000),
    )
    assert decision.allowed is False
    assert decision.reason == policy.REASON_OVER_CAP
    assert decision.detail["cap_type"] == "weekly"
    assert decision.detail["spent_usdc"] == 4_950_000


def test_rule_missing_and_inactive_and_expired():
    assert check(rule=None).reason == policy.REASON_RULE_MISSING
    assert check(rule=make_rule(active=False)).reason == policy.REASON_RULE_INACTIVE
    assert (
        check(rule=make_rule(expires_at=NOW - 1)).reason
        == policy.REASON_RULE_EXPIRED
    )


def test_payee_must_be_allowlisted_on_the_row_and_the_rule():
    assert (
        check(payee=make_payee(allowlisted=False)).reason
        == policy.REASON_PAYEE_NOT_ALLOWED
    )
    assert (
        check(rule=make_rule(payee_allowlist=["someone_else"])).reason
        == policy.REASON_PAYEE_NOT_ALLOWED
    )


def test_destination_is_checked_and_cannot_be_the_desk():
    decision = check(payee=make_payee(wallet=DESK))
    assert decision.allowed is False
    assert decision.reason == policy.REASON_DESTINATION

    decision = check(payee=make_payee(wallet="not-a-key"))
    assert decision.reason == policy.REASON_DESTINATION


def test_amount_must_be_positive_integer_base_units():
    assert check(amount_in_usdc=0).reason == policy.REASON_AMOUNT_INVALID
    assert check(amount_in_usdc=-1).reason == policy.REASON_AMOUNT_INVALID
    assert check(amount_in_usdc=100_000.0).reason == policy.REASON_AMOUNT_INVALID


def test_rate_at_minimum_is_allowed_and_below_is_not():
    assert check(quote=quote(rate_micro=1_390_000_000)).allowed is True
    decision = check(quote=quote(rate_micro=1_389_999_999))
    assert decision.allowed is False
    assert decision.reason == policy.REASON_RATE_TOO_LOW


def test_approval_threshold_is_strict_and_holds():
    rule = make_rule(approval_threshold_usdc=100_000)
    assert check(rule=rule, amount_in_usdc=100_000).allowed is True
    decision = check(
        rule=rule,
        amount_in_usdc=100_001,
        quote=quote(amount_in_usdc=100_001, amount_out_cngn=137_201_372),
    )
    assert decision.allowed is False
    assert decision.reason == policy.REASON_APPROVAL_REQUIRED


def test_unknown_pending_blocks_only_the_matching_attempt():
    decision = check(unresolved_unknown=True)
    assert decision.allowed is False
    assert decision.reason == policy.REASON_UNKNOWN_PENDING

    payouts = [
        SimpleNamespace(payee_id="payee_1", amount_in_usdc=100_000, status="unknown"),
        SimpleNamespace(payee_id="payee_1", amount_in_usdc=200_000, status="unknown"),
        SimpleNamespace(payee_id="payee_2", amount_in_usdc=100_000, status="unknown"),
    ]
    assert policy.has_unresolved_unknown(
        payouts, payee_id="payee_1", amount_in_usdc=100_000
    )
    assert not policy.has_unresolved_unknown(
        payouts, payee_id="payee_1", amount_in_usdc=150_000
    )
    assert not policy.has_unresolved_unknown(
        [SimpleNamespace(payee_id="payee_1", amount_in_usdc=100_000, status="settled")],
        payee_id="payee_1",
        amount_in_usdc=100_000,
    )


def test_one_payout_per_run_guard():
    decision = check(paid_this_run=True)
    assert decision.allowed is False
    assert decision.reason == policy.REASON_ONE_ACTION


def test_quote_must_belong_to_the_desk_and_match_the_amount():
    assert (
        check(quote=quote(desk="9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3")).reason
        == policy.REASON_QUOTE_INVALID
    )
    assert (
        check(quote=quote(amount_in_usdc=200_000)).reason
        == policy.REASON_QUOTE_INVALID
    )
