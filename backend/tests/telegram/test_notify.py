from __future__ import annotations

from backend.telegram.config import TelegramConfig
from backend.telegram.notify import TelegramNotifier, notify, payer_of
from telegram_support import OTHER_USER, USER, WALLET_A, WALLET_B, make_harness


def notifier(harness):
    return TelegramNotifier(harness.bot, harness.store, harness.config)


def test_settled_event_goes_to_every_linked_chat():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)
    harness.store.link(OTHER_USER, WALLET_A)

    sent = notifier(harness).notify(
        {
            "type": "payout.settled",
            "payer": WALLET_A,
            "amount_in_usdc": 5_000_000,
            "amount_out_cngn": 7_686_250_000,
            "payee_name": "Ada",
            "receipt_id": "rcpt_9",
        }
    )

    assert sent == 2
    texts = harness.transport.sent_texts()
    assert all("Payout settled" in text for text in texts)
    assert all("https://nr.test/r/rcpt_9" in text for text in texts)
    assert all("Ada" in text for text in texts)


def test_failed_event_carries_the_typed_code_and_failure_line():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    sent = notifier(harness).notify(
        {
            "type": "payout.failed",
            "payer": WALLET_A,
            "error_code": "CHAIN_ERROR",
            "payout_id": "py_1",
        }
    )

    assert sent == 1
    text = harness.transport.sent_texts()[-1]
    assert "Code: CHAIN_ERROR" in text
    assert "No money moved." in text


def test_held_event_says_nothing_was_sent():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    sent = notifier(harness).notify(
        {
            "type": "payout.held",
            "payer": WALLET_A,
            "error_code": "RATE_TOO_LOW",
            "amount_in_usdc": 5_000_000,
            "amount_out_cngn": 7_686_250_000,
        }
    )

    assert sent == 1
    text = harness.transport.sent_texts()[-1]
    assert "held" in text.lower()
    assert "Code: RATE_TOO_LOW" in text
    assert "No money moved." in text


def test_quote_expired_event_has_the_expiry_code():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    sent = notifier(harness).notify(
        {"type": "quote.expired", "payer": WALLET_A, "quote_id": "q_1"}
    )

    assert sent == 1
    text = harness.transport.sent_texts()[-1]
    assert "Quote expired" in text
    assert "Code: QUOTE_EXPIRED" in text
    assert "No money moved." in text


def test_unknown_event_is_ignored():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    assert notifier(harness).notify({"type": "desk.low_inventory"}) == 0
    assert notifier(harness).notify({"type": "payout.settled"}) == 0
    assert not harness.transport.sent_texts()


def test_event_without_a_linked_chat_is_ignored():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    sent = notifier(harness).notify(
        {"type": "payout.settled", "payer": WALLET_B, "receipt_id": "rcpt_1"}
    )

    assert sent == 0
    assert not harness.transport.sent_texts()


def test_nested_event_shapes_are_flattened():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    event = {
        "type": "payout.settled",
        "data": {"payer": WALLET_A, "payee_name": "Ada"},
        "payout": {
            "id": "py_7",
            "amount_in_usdc": 5_000_000,
            "amount_out_cngn": 7_686_250_000,
            "receipt_id": "rcpt_7",
        },
    }

    assert payer_of(event) == WALLET_A
    assert notifier(harness).notify(event) == 1
    text = harness.transport.sent_texts()[-1]
    assert "https://nr.test/r/rcpt_7" in text


def test_module_level_notify_wrapper():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)

    sent = notify(
        {"type": "payout.failed", "payer": WALLET_A, "error_code": "OVER_CAP"},
        bot=harness.bot,
        store=harness.store,
        config=harness.config,
    )

    assert sent == 1
    assert "Code: OVER_CAP" in harness.transport.sent_texts()[-1]


def test_held_notification_offers_approve_only_when_the_flow_is_enabled():
    harness = make_harness()
    harness.store.link(USER, WALLET_A)
    event = {
        "type": "payout.held",
        "payer": WALLET_A,
        "payout_id": "py_held",
        "error_code": "RATE_TOO_LOW",
    }

    assert notifier(harness).notify(event) == 1
    assert harness.transport.sent_markup()[-1] is None

    enabled = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        approvals_enabled=True,
    )
    enabled_harness = make_harness(config=enabled)
    enabled_harness.store.link(USER, WALLET_A)

    assert TelegramNotifier(
        enabled_harness.bot, enabled_harness.store, enabled
    ).notify(event) == 1
    markup = enabled_harness.transport.sent_markup()[-1]
    assert markup["inline_keyboard"][0][0]["callback_data"] == "approve:py_held"

    enabled_harness.api.approve_supported = False
    enabled_harness.callback("approve:py_held")
    text = enabled_harness.transport.sent_texts()[-1]
    assert "Code: APPROVAL_FLOW_DISABLED" in text
    assert "No money moved." in text

