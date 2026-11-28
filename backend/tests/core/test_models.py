"""Domain math, state transitions and the receipt memo."""

from __future__ import annotations

import hashlib
import json

import pytest

from backend.core.models import (
    PayoutStatus,
    QuoteStatus,
    assert_transition,
    can_transition,
    cngn_for_usdc,
    memo_hash,
    min_out_for,
    new_id,
    receipt_memo,
    spread_fee_usdc,
)


def test_money_math_is_integer_only():
    assert cngn_for_usdc(5_000_000, 1_400_000_000) == 7_000_000_000
    assert cngn_for_usdc(1, 1_400_000_000) == 1_400
    # Floors, never rounds up.
    assert cngn_for_usdc(1, 1_400_001) == 1
    assert spread_fee_usdc(5_000_000, 200) == 100_000
    assert min_out_for(7_000_000_000, 9950) == 6_965_000_000


def test_money_math_rejects_negative():
    with pytest.raises(ValueError):
        cngn_for_usdc(-1, 1_400_000_000)
    with pytest.raises(ValueError):
        min_out_for(-1, 9950)


def test_payout_transitions_are_monotonic():
    assert can_transition(PayoutStatus.QUOTED, PayoutStatus.BUILT)
    assert can_transition(PayoutStatus.BUILT, PayoutStatus.SUBMITTED)
    assert can_transition(PayoutStatus.SUBMITTED, PayoutStatus.SETTLED)
    assert can_transition(PayoutStatus.SUBMITTED, PayoutStatus.UNKNOWN)
    assert can_transition(PayoutStatus.UNKNOWN, PayoutStatus.SETTLED)
    assert can_transition(PayoutStatus.HELD, PayoutStatus.BUILT)

    assert not can_transition(PayoutStatus.SETTLED, PayoutStatus.SUBMITTED)
    # The critical rule: unknown is never blindly retried.
    assert not can_transition(PayoutStatus.UNKNOWN, PayoutStatus.SUBMITTED)
    assert not can_transition(PayoutStatus.UNKNOWN, PayoutStatus.BUILT)
    assert not can_transition(PayoutStatus.FAILED, PayoutStatus.BUILT)


def test_assert_transition_raises_value_error():
    with pytest.raises(ValueError):
        assert_transition(PayoutStatus.SETTLED, PayoutStatus.BUILT)


def test_quote_status_values():
    assert QuoteStatus.LIVE.value == "live"
    assert str(QuoteStatus.USED) == "used"


def test_ids_are_prefixed_and_unique():
    first = new_id("po")
    second = new_id("po")
    assert first.startswith("po_")
    assert first != second


def test_receipt_memo_is_canonical_and_hashable():
    memo = receipt_memo(
        receipt_id="rc_1",
        payout_id="po_1",
        payer="payer",
        recipient="recipient",
        usdc=5_000_000,
        cngn=7_000_000_000,
        rate_micro=1_400_000_000,
        nonce="qt_1",
        created_at="2026-11-28T00:00:00+00:00",
        desk="desk",
    )
    payload = json.loads(memo)
    assert payload["v"] == 1
    assert payload["kind"] == "nairarail.receipt"
    assert payload["usdc"] == 5_000_000
    assert payload["cngn"] == 7_000_000_000

    digest = memo_hash(memo)
    assert digest == hashlib.sha256(memo.encode()).hexdigest()
    # Canonical JSON is stable.
    assert memo == json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    )


def test_mapping_access_for_adapters():
    from backend.core.models import Quote

    quote = Quote(
        id="qt_1",
        payer="p",
        payee_id="payee_1",
        amount_in_usdc=1_000_000,
        rate_micro=1_400_000_000,
        amount_out_cngn=1_400_000_000,
        min_out_cngn=1_393_000_000,
        fee_usdc=20_000,
        spread_bps=200,
        expires_at=4_000_000_000,
        desk="desk",
    )
    assert quote["rate_micro"] == 1_400_000_000
    assert quote.get("missing", "fallback") == "fallback"
    assert "amount_out_cngn" in list(quote.keys())
    assert quote.to_dict()["desk"] == "desk"
    assert not quote.is_expired(1)
    # B2 compatibility aliases.
    assert quote.quote_id == "qt_1"
    assert quote.expires_at_epoch == 4_000_000_000
