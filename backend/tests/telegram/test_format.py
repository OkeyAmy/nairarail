from __future__ import annotations

from datetime import datetime, timezone

from backend.telegram import format as fmt
from backend.telegram.handlers import parse_usdc_amount
from telegram_support import RATE_MICRO, SPREAD_BPS, cngn_for


def test_usdc_and_naira_formatting_is_integer_exact():
    assert fmt.format_usdc(5_000_000) == "5.00 USDC"
    assert fmt.format_usdc(5_250_000) == "5.25 USDC"
    assert fmt.format_usdc(1) == "0.000001 USDC"
    assert fmt.format_usdc(5_123_456) == "5.123456 USDC"
    assert fmt.format_ngn(7_000_000_000) == "₦7,000.00"
    assert fmt.format_ngn(1) == "₦0.000001"
    assert fmt.format_rate(RATE_MICRO) == "₦1,537.25"
    assert fmt.format_rate(RATE_MICRO + 250_000) == "₦1,537.50"
    assert fmt.format_spread(SPREAD_BPS) == "2.0%"
    assert fmt.format_spread(255) == "2.55%"
    assert fmt.format_duration(45) == "45s"
    assert fmt.format_duration(125) == "2m 05s"


def test_parse_epoch_accepts_epoch_millis_and_iso():
    assert fmt.parse_epoch(1_700_000_000) == 1_700_000_000
    assert fmt.parse_epoch(1_700_000_000_000) == 1_700_000_000
    assert fmt.parse_epoch("2026-11-28T09:00:00Z") == int(
        datetime(2026, 11, 28, 9, tzinfo=timezone.utc).timestamp()
    )
    assert fmt.parse_epoch("not a date") is None


def test_rate_text_reports_source_timestamp_and_freshness():
    state = {
        "rate_micro": RATE_MICRO,
        "spread_bps": SPREAD_BPS,
        "max_usdc": 5_000_000,
        "paused": False,
        "updated_at": "2023-11-14T22:13:20Z",
    }

    fresh = fmt.rate_text(
        state,
        source="GET /v1/desk/state",
        now=1_700_000_010,
        stale_seconds=120,
    )
    assert f"1 USDC = {fmt.format_rate(RATE_MICRO)}" in fresh
    assert "Rate source: GET /v1/desk/state" in fresh
    assert "Rate as of: 22:13:20 UTC" in fresh
    assert "Rate status: fresh" in fresh

    stale = fmt.rate_text(
        state,
        source="GET /v1/desk/state",
        now=1_700_001_000,
        stale_seconds=120,
    )
    assert "Rate status: stale" in stale

    unknown = fmt.rate_text(
        {"rate_micro": RATE_MICRO, "spread_bps": SPREAD_BPS, "max_usdc": 0},
        source="GET /v1/config",
        now=1_700_000_010,
    )
    assert "Rate source: GET /v1/config" in unknown
    assert "Rate as of: not provided" in unknown
    assert "Rate status: unknown" in unknown


def test_parse_usdc_amount_rejects_rounding():
    assert parse_usdc_amount("5") == 5_000_000
    assert parse_usdc_amount("5.25") == 5_250_000
    assert parse_usdc_amount("$5") == 5_000_000
    assert parse_usdc_amount("5usdc") == 5_000_000
    assert parse_usdc_amount("5,000.5") == 5_000_500_000
    assert parse_usdc_amount("0") is None
    assert parse_usdc_amount("-1") is None
    assert parse_usdc_amount("1.1234567") is None
    assert parse_usdc_amount("abc") is None


def test_quote_card_shows_both_amounts_and_expiry():
    quote = {
        "id": "q_1",
        "amount_in_usdc": 5_000_000,
        "rate_micro": RATE_MICRO,
        "amount_out_cngn": cngn_for(5_000_000),
        "min_out_cngn": cngn_for(5_000_000) * 9950 // 10_000,
        "fee_usdc": 0,
        "spread_bps": SPREAD_BPS,
        "expires_at": 1_700_000_045,
        "created_at": "2023-11-14T22:13:20Z",
        "desk": "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u",
    }

    text = fmt.quote_card(quote, payee_name="Ada", now=1_700_000_000)

    assert "Quote — Ada" in text
    assert "Send: 5.00 USDC" in text
    assert f"Rate: 1 USDC = {fmt.format_rate(RATE_MICRO)}" in text
    assert "Rate source: POST /v1/quotes (firm quote)" in text
    assert "Rate as of: 22:13:20 UTC" in text
    assert "Rate status: fresh" in text
    assert f"They receive: {fmt.format_ngn(cngn_for(5_000_000))}" in text
    assert f"Min received: {fmt.format_ngn(cngn_for(5_000_000) * 9950 // 10_000)}" in text
    assert "Expires: in 45s" in text
    assert "Tap Confirm to pay" in text


def test_expired_quote_card_is_flagged_stale():
    quote = {
        "id": "q_1",
        "amount_in_usdc": 5_000_000,
        "rate_micro": RATE_MICRO,
        "amount_out_cngn": cngn_for(5_000_000),
        "min_out_cngn": cngn_for(5_000_000),
        "fee_usdc": 0,
        "spread_bps": SPREAD_BPS,
        "expires_at": 1_700_000_010,
        "created_at": "2023-11-14T22:13:20Z",
    }

    text = fmt.quote_card(quote, payee_name="Ada", now=1_700_000_020)

    assert "Expires: expired" in text
    assert "Rate status: stale" in text


def test_quote_keyboard_uses_contract_callback_data():
    markup = fmt.quote_keyboard("q_abc")
    buttons = markup["inline_keyboard"][0]
    assert [button["text"] for button in buttons] == ["Confirm", "Refresh", "Cancel"]
    assert [button["callback_data"] for button in buttons] == [
        "pay:q_abc",
        "refresh:q_abc",
        "cancel:q_abc",
    ]


def test_payday_keyboard_and_card():
    rows = [
        {
            "payee_name": "Ada",
            "amount_in_usdc": 5_000_000,
            "amount_out_cngn": cngn_for(5_000_000),
        },
        {
            "payee_name": "Bola",
            "amount_in_usdc": 10_000_000,
            "amount_out_cngn": cngn_for(10_000_000),
        },
    ]
    text = fmt.payday_card(
        rows,
        total_in_usdc=15_000_000,
        total_out_cngn=cngn_for(15_000_000),
        token="tok",
        expires_at=1_700_000_045,
        now=1_700_000_000,
    )
    assert "Payday — 2 payouts" in text
    assert f"1. Ada — 5.00 USDC → {fmt.format_ngn(cngn_for(5_000_000))}" in text
    assert f"Total: 15.00 USDC → {fmt.format_ngn(cngn_for(15_000_000))}" in text
    assert "Quotes expire in 45s." in text

    markup = fmt.payday_keyboard("tok", 2)
    assert markup["inline_keyboard"][0][0]["callback_data"] == "payday:tok"
    assert markup["inline_keyboard"][0][1]["callback_data"] == "payday_cancel:tok"


def test_failure_always_says_no_money_moved():
    text = fmt.failure_text("CHAIN_ERROR")
    assert "Code: CHAIN_ERROR" in text
    assert "No money moved." in text

    expired = fmt.expired_text()
    assert "No money moved." in expired

    held = fmt.held_text({"amount_in_usdc": 5_000_000, "amount_out_cngn": 7_000_000_000})
    assert "No money moved." in held

    paused = fmt.paused_text()
    assert "No money moved." in paused


def test_unknown_outcome_still_carries_a_code_and_the_failure_line():
    text = fmt.failure_text("UNKNOWN_OUTCOME")
    assert "UNKNOWN_OUTCOME" in text
    assert "No money moved." in text
    assert "Do not retry" in text


def test_rate_text_uses_the_api_stale_flag_and_never_invents_fields():
    state = {
        "rate_micro": RATE_MICRO,
        "source": "jupiter",
        "at": 1_700_000_000,
        "expires_at": 1_700_000_045,
        "stale": False,
    }

    fresh = fmt.rate_text(state, now=1_700_000_010)
    assert "1 USDC = ₦1,537.25" in fresh
    assert "Rate source: jupiter" in fresh
    assert "Rate as of: 22:13:20 UTC" in fresh
    assert "Rate status: fresh" in fresh
    assert "Spread:" not in fresh
    assert "Desk:" not in fresh

    stale = fmt.rate_text({**state, "stale": True}, now=1_700_000_010)
    assert "Rate status: stale" in stale

    expired = fmt.rate_text({**state, "expires_at": 1_700_000_005}, now=1_700_000_010)
    assert "Rate status: stale" in expired

    unknown = fmt.rate_text({"rate_micro": RATE_MICRO, "source": "jupiter"})
    assert "Rate as of: not provided" in unknown
    assert "Rate status: unknown" in unknown
    assert "fresh" not in unknown


def test_rate_unavailable_text_is_typed_and_does_not_guess():
    text = fmt.rate_unavailable_text("RATE_UNAVAILABLE")

    assert "Rate unavailable." in text
    assert "Code: RATE_UNAVAILABLE" in text
    assert "No money moved." in text
    assert fmt.format_rate(RATE_MICRO) not in text


def test_welcome_help_rules_and_status():
    unlinked = fmt.welcome_text()
    assert "/connect" in unlinked
    assert "/link" not in unlinked
    assert "Devnet only" in unlinked
    linked = fmt.welcome_text(linked="DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u")
    assert "Linked wallet: DxFV…H72u" in linked

    help_text = fmt.help_text()
    for command in (
        "/connect",
        "/rate",
        "/pay",
        "/payday",
        "/status",
        "/receipt",
        "/rules",
    ):
        assert command in help_text
    assert "/link <wallet>" not in help_text
    assert "signing the message" in help_text

    rules = fmt.rules_text(
        {
            "per_payout_cap_usdc": 5_000_000,
            "weekly_cap_usdc": 20_000_000,
            "min_rate_micro": RATE_MICRO - 1_000_000,
            "approval_threshold_usdc": 10_000_000,
            "payee_allowlist": ["a", "b"],
            "expires_at": 1_800_000_000,
            "version": 3,
        }
    )
    assert "Per payout: 5.00 USDC" in rules
    assert "Per week: 20.00 USDC" in rules
    assert f"Minimum rate: {fmt.format_rate(RATE_MICRO - 1_000_000)}" in rules
    assert "Payees allowed: 2" in rules

    status = fmt.status_text(
        {
            "status": "settled",
            "amount_in_usdc": 5_000_000,
            "amount_out_cngn": cngn_for(5_000_000),
            "txid": "sig1",
            "created_at": "2026-11-28T09:00:00Z",
        },
        payee_name="Ada",
        receipt_url="https://nr.test/r/rcpt_1",
    )
    assert "Status: Settled" in status
    assert fmt.format_ngn(cngn_for(5_000_000)) in status
    assert "https://nr.test/r/rcpt_1" in status


def test_notification_texts():
    settled = fmt.settled_notification(
        {"amount_in_usdc": 5_000_000, "amount_out_cngn": 7_000_000_000},
        receipt_url="https://nr.test/r/rcpt_1",
    )
    assert "Payout settled" in settled
    assert "https://nr.test/r/rcpt_1" in settled

    failed = fmt.failed_notification({"error_code": "INSUFFICIENT_USDC"})
    assert "INSUFFICIENT_USDC" in failed
    assert "No money moved." in failed

    held = fmt.held_notification({"amount_in_usdc": 5_000_000})
    assert "held" in held.lower()
    assert "No money moved." in held

    expired = fmt.quote_expired_notification({})
    assert "Quote expired" in expired
    assert "No money moved." in expired


def test_payday_summary_counts_held_and_empty():
    text = fmt.payday_summary_text(paid=0, failed=0, held=0, expired=2)
    assert "Expired quotes: 2" in text
    assert "Code: QUOTE_EXPIRED" in text
    assert "No money moved." in text

    text = fmt.payday_summary_text(
        paid=1, failed=1, held=1, receipts=["https://nr.test/r/rcpt_1"]
    )
    assert "Paid: 1" in text
    assert "Failed: 1" in text
    assert "Held: 1" in text
    assert "https://nr.test/r/rcpt_1" in text
