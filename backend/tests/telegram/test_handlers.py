from __future__ import annotations

from backend.telegram import format as fmt
from backend.telegram.config import TelegramConfig
from backend.telegram.handlers import ApiError
from telegram_support import (
    OTHER_CHAT,
    OTHER_USER,
    RATE_MICRO,
    SAMPLE_RULE,
    USER,
    WALLET_A,
    WALLET_B,
    callback_update,
    cngn_for,
    make_harness,
    message_update,
)


def linked_harness(**kwargs):
    harness = make_harness(**kwargs)
    harness.store.link(USER, WALLET_A)
    return harness


def quote_button(markup: dict, label: str) -> str:
    for row in markup["inline_keyboard"]:
        for button in row:
            if button["text"] == label:
                return button["callback_data"]
    raise AssertionError(f"no {label} button in {markup}")


# --------------------------------------------------------------- start / help
def test_start_unlinked_asks_for_a_wallet():
    harness = make_harness()

    assert harness.send("/start") is True

    text = harness.transport.sent_texts()[-1]
    assert "link" in text.lower()
    assert "/connect" in text
    assert "/link <wallet>" not in text
    assert "No money moves until you tap Confirm" in text


def test_start_linked_shows_wallet():
    harness = linked_harness()

    harness.send("/start")

    assert f"Linked wallet: {WALLET_A[:4]}…{WALLET_A[-4:]}" in harness.transport.sent_texts()[-1]


def test_help_lists_the_money_commands():
    harness = make_harness()

    harness.send("/help")

    text = harness.transport.sent_texts()[-1]
    for command in ("/connect", "/rate", "/pay", "/payday", "/status", "/receipt"):
        assert command in text
    assert "/link <wallet>" not in text


def test_unknown_command_points_at_help():
    harness = make_harness()

    harness.send("/frobnicate")

    assert "/help" in harness.transport.sent_texts()[-1]


def test_non_command_text_gets_a_hint():
    harness = make_harness()

    harness.send("hello")

    assert "/help" in harness.transport.sent_texts()[-1]


# ----------------------------------------------------------------------- link
def test_link_is_not_a_command_and_never_links_a_typed_address():
    harness = make_harness()

    harness.send(f"/link {WALLET_A}")

    text = harness.transport.sent_texts()[-1]
    assert "Unknown command /link" in text
    assert "/help" in text
    assert harness.store.get(USER) is None
    assert not harness.api.calls


def test_link_cannot_be_smuggled_in_as_text_or_another_case():
    harness = make_harness()

    for attempt in (f"/LINK {WALLET_A}", f"/link@{harness.config.bot_username} {WALLET_A}"):
        harness.send(attempt)
        assert harness.store.get(USER) is None
    assert all("Unknown command" in text for text in harness.transport.sent_texts())


def test_unlink_and_revoke_clear_the_wallet():
    harness = linked_harness()

    harness.send("/unlink")

    assert harness.store.get(USER) is None
    assert "nothing else to revoke" in harness.transport.sent_texts()[-1].lower()

    harness.store.link(USER, WALLET_A)
    harness.send("/revoke")
    assert harness.store.get(USER) is None


# ----------------------------------------------------------------------- rate
def test_rate_reads_the_public_rate_endpoint():
    harness = linked_harness()

    harness.send("/rate")

    text = harness.transport.sent_texts()[-1]
    assert f"1 USDC = {fmt.format_rate(RATE_MICRO)}" in text
    assert "Rate source: fixed" in text
    assert "Rate as of:" in text
    assert "Rate status: fresh" in text
    assert ("rate", USER, None) in harness.api.auth_calls
    assert not [call for call in harness.api.calls if call[0] == "desk_state"]
    assert not [call for call in harness.api.calls if call[0] == "config"]
    # The public endpoint does not invent spread or inventory.
    assert "Spread:" not in text
    assert "Desk:" not in text


def test_rate_shows_the_api_stale_flag_without_guessing():
    harness = linked_harness()
    harness.api.rate_stale = True

    harness.send("/rate")

    text = harness.transport.sent_texts()[-1]
    assert "Rate status: stale" in text
    assert f"1 USDC = {fmt.format_rate(RATE_MICRO)}" in text


def test_rate_derives_staleness_from_an_old_timestamp():
    harness = linked_harness()
    harness.api.rate_stale = None  # unset: fall back to the timestamp
    harness.api.rate_expires_at = None

    harness.clock.advance(600)
    harness.send("/rate")

    assert "Rate status: stale" in harness.transport.sent_texts()[-1]


def test_rate_is_available_to_unlinked_chats_without_a_wallet():
    harness = make_harness()

    harness.send("/rate")

    text = harness.transport.sent_texts()[-1]
    assert f"1 USDC = {fmt.format_rate(RATE_MICRO)}" in text
    assert "Rate source: fixed" in text
    assert "Rate status: fresh" in text
    assert ("rate", USER, None) in harness.api.auth_calls
    assert not [call for call in harness.api.calls if call[0] == "config"]
    assert not [call for call in harness.api.calls if call[0] == "desk_state"]


def test_rate_unavailable_is_typed_and_never_falls_back_to_config():
    harness = linked_harness()
    harness.api.fail("rate", "RATE_UNAVAILABLE", "the live source is down")

    harness.send("/rate")

    text = harness.transport.sent_texts()[-1]
    assert "Rate unavailable" in text
    assert "Code: RATE_UNAVAILABLE" in text
    assert "no fallback was shown as live" in text
    assert "No money moved." in text
    assert not [call for call in harness.api.calls if call[0] == "config"]
    assert fmt.format_rate(RATE_MICRO) not in text


def test_rate_transport_failure_is_typed_without_a_config_fallback():
    harness = linked_harness()
    harness.api.fail("rate", "CHAIN_UNAVAILABLE", "down")

    harness.send("/rate")

    text = harness.transport.sent_texts()[-1]
    assert "Rate unavailable" in text
    assert "Code: CHAIN_UNAVAILABLE" in text
    assert "No money moved." in text
    assert not [call for call in harness.api.calls if call[0] == "config"]


def test_rate_and_quote_follow_the_live_fake_api_rate():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    live_rate = RATE_MICRO + 7_250_000
    harness.api.rate_micro = live_rate
    harness.api.desk["rate_micro"] = live_rate
    harness.api.config_data["rate_micro"] = live_rate

    harness.send("/rate")
    rate_text = harness.transport.sent_texts()[-1]
    assert f"1 USDC = {fmt.format_rate(live_rate)}" in rate_text

    harness.send("/pay 5 Ada")
    card = harness.transport.sent_texts()[-1]
    assert f"Rate: 1 USDC = {fmt.format_rate(live_rate)}" in card
    assert fmt.format_ngn(5_000_000 * live_rate // 1_000_000) in card


# ------------------------------------------------------------------------ pay
def test_pay_requires_a_linked_wallet():
    harness = make_harness()

    harness.send("/pay 5 Ada")

    text = harness.transport.sent_texts()[-1]
    assert "No wallet linked" in text
    assert "Code: AUTH" in text
    assert "No money moved." in text
    assert not harness.api.calls


def test_pay_quotes_by_name_and_renders_a_card():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)

    harness.send("/pay 5.25 Ada")

    quote_calls = [call for call in harness.api.calls if call[0] == "create_quote"]
    assert quote_calls == [("create_quote", WALLET_A, "payee_1", 5_250_000)]
    text = harness.transport.sent_texts()[-1]
    assert "Quote — Ada" in text
    assert "Send: 5.25 USDC" in text
    assert f"Rate: 1 USDC = {fmt.format_rate(RATE_MICRO)}" in text
    assert "Rate source: POST /v1/quotes (firm quote)" in text
    assert "Rate status: fresh" in text
    assert f"They receive: {fmt.format_ngn(cngn_for(5_250_000))}" in text

    markup = harness.transport.sent_markup()[-1]
    assert quote_button(markup, "Confirm").startswith("pay:q_")
    assert quote_button(markup, "Refresh").startswith("refresh:q_")
    assert quote_button(markup, "Cancel").startswith("cancel:q_")


def test_pay_uses_the_only_saved_payee_when_none_is_named():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)

    harness.send("/pay 5")

    assert any(call[0] == "create_quote" for call in harness.api.calls)
    assert "Quote — Ada" in harness.transport.sent_texts()[-1]


def test_pay_lists_payees_when_several_match_nothing():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.api.add_payee("Bola", "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU")

    harness.send("/pay 5")

    text = harness.transport.sent_texts()[-1]
    assert "Which payee?" in text
    assert "Ada" in text and "Bola" in text
    assert not any(call[0] == "create_quote" for call in harness.api.calls)


def test_pay_reports_an_unknown_payee():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)

    harness.send("/pay 5 Nobody")

    text = harness.transport.sent_texts()[-1]
    assert "No payee matched: Nobody" in text
    assert "Code: NOT_FOUND" in text
    assert "No money moved." in text


def test_pay_creates_a_payee_for_a_raw_wallet():
    harness = linked_harness()

    harness.send(f"/pay 5 {WALLET_B}")

    create_calls = [call for call in harness.api.calls if call[0] == "create_payee"]
    assert create_calls and create_calls[0][3] == WALLET_B
    assert any(call[0] == "create_quote" for call in harness.api.calls)


def test_pay_rejects_a_bad_amount():
    harness = linked_harness()

    harness.send("/pay nope Ada")

    text = harness.transport.sent_texts()[-1]
    assert "Not an amount" in text
    assert "Code: VALIDATION" in text
    assert "No money moved." in text
    assert not any(call[0] == "create_quote" for call in harness.api.calls)


def test_pay_quote_failure_is_typed_and_says_no_money_moved():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.api.fail("create_quote", "OVER_CAP", "over the cap")

    harness.send("/pay 5 Ada")

    text = harness.transport.sent_texts()[-1]
    assert "Code: OVER_CAP" in text
    assert "No money moved." in text


def test_pay_is_blocked_while_paused():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.store.set_state(USER, "paused", "1")

    harness.send("/pay 5 Ada")

    assert "Payments paused" in harness.transport.sent_texts()[-1]
    assert "Code: DESK_PAUSED" in harness.transport.sent_texts()[-1]
    assert not any(call[0] == "create_quote" for call in harness.api.calls)

    harness.send("/resume")
    assert "resumed" in harness.transport.sent_texts()[-1].lower()
    harness.send("/pay 5 Ada")
    assert any(call[0] == "create_quote" for call in harness.api.calls)


# ------------------------------------------------------------------- callbacks
def test_confirm_pays_and_sends_the_receipt_link():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    assert harness.callback(f"pay:{quote_id}") is True

    payout_calls = [call for call in harness.api.calls if call[0] == "create_payout"]
    assert payout_calls == [("create_payout", WALLET_A, quote_id, True)]
    edited = harness.transport.edited_texts()[-1]
    assert "Paid ✅" in edited
    assert fmt.format_ngn(cngn_for(5_000_000)) in edited
    assert "No money moved." not in edited
    assert any("https://nr.test/r/rcpt_1" in text for text in harness.transport.sent_texts())
    assert harness.transport.edited_markup()[-1] == {"inline_keyboard": []}
    assert harness.transport.payloads("answerCallbackQuery")


def test_confirm_failure_shows_the_typed_code_and_no_money_moved():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]
    harness.api.payout_error = ApiError("INSUFFICIENT_USDC", "not enough USDC")

    harness.callback(f"pay:{quote_id}")

    edited = harness.transport.edited_texts()[-1]
    assert "Code: INSUFFICIENT_USDC" in edited
    assert "No money moved." in edited
    assert not any("Receipt:" in text for text in harness.transport.sent_texts())


def test_confirm_when_rules_are_missing_shows_the_rules_link():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]
    harness.api.payout_error = ApiError("RULES_REQUIRED", "rules required")

    harness.callback(f"pay:{quote_id}")

    edited = harness.transport.edited_texts()[-1]
    assert "Code: RULES_REQUIRED" in edited
    assert "No money moved." in edited
    assert harness.transport.edited_markup()[-1]["inline_keyboard"][0][0][
        "url"
    ] == "https://nr.test/app#rules"


def test_confirm_held_shows_held_and_no_money_moved():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.api.payout_status = "held"
    harness.api.payout_error_code = "RATE_TOO_LOW"
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    harness.callback(f"pay:{quote_id}")

    edited = harness.transport.edited_texts()[-1]
    assert "Payout held." in edited
    assert "No money moved." in edited


def test_confirm_without_dev_mode_hands_out_the_signing_link():
    config = TelegramConfig(
        bot_token="test-token",
        api_url="http://127.0.0.1:8790",
        public_url="https://nr.test",
        dev_mode=False,
        rate_capacity=100,
        rate_refill_seconds=0.001,
    )
    harness = linked_harness(config=config)
    harness.api.add_payee("Ada", WALLET_B)
    harness.api.payout_status = "built"
    harness.api.unsigned_tx = "base64-partial-transaction"

    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    assert harness.callback(f"pay:{quote_id}") is True

    edited = harness.transport.edited_texts()[-1]
    assert "Payout ready to sign." in edited
    assert "https://nr.test/app/sign/py_1" in edited
    assert "No money moved." in edited
    button = harness.transport.edited_markup()[-1]["inline_keyboard"][0][0]
    assert button["text"] == "Open payer app to sign"
    assert button["url"] == "https://nr.test/app/sign/py_1"


def test_expired_quote_edits_the_message_and_does_not_pay():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    harness.clock.advance(46)
    harness.callback(f"pay:{quote_id}")

    assert not any(call[0] == "create_payout" for call in harness.api.calls)
    edited = harness.transport.edited_texts()[-1]
    assert "Quote expired." in edited
    assert "Code: QUOTE_EXPIRED" in edited
    assert "No money moved." in edited
    assert harness.transport.edited_markup()[-1] == {"inline_keyboard": []}


def test_a_quote_belongs_to_the_chat_that_created_it():
    harness = linked_harness()
    harness.store.link(OTHER_USER, WALLET_B)
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    harness.callback(f"pay:{quote_id}", user_id=OTHER_USER, chat_id=OTHER_CHAT)

    assert not any(call[0] == "create_payout" for call in harness.api.calls)
    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers and answers[-1]["show_alert"] is True


def test_refresh_replaces_the_quote_and_keyboard():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    first = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    harness.callback(f"refresh:{first}")

    quote_calls = [call for call in harness.api.calls if call[0] == "create_quote"]
    assert len(quote_calls) == 2
    assert quote_calls[1][3] == 5_000_000
    new = quote_button(harness.transport.edited_markup()[-1], "Confirm").split(":")[1]
    assert new != first
    assert "Quote — Ada" in harness.transport.edited_texts()[-1]

    harness.callback(f"pay:{first}")
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


def test_cancel_does_not_pay():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = quote_button(harness.transport.sent_markup()[-1], "Confirm").split(":")[1]

    harness.callback(f"cancel:{quote_id}")

    assert "Cancelled." in harness.transport.edited_texts()[-1]
    assert "No money moved." in harness.transport.edited_texts()[-1]
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


def test_callback_requires_a_link():
    harness = make_harness()

    harness.callback("pay:q_1")

    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers and "Link a wallet" in answers[-1]["text"]
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


# ------------------------------------------------------------- status/receipt
def test_status_reads_the_latest_payout():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    harness.api.add_payout(
        payout_id="py_old",
        payee_id="payee_1",
        amount_in_usdc=1_000_000,
        receipt_id="rcpt_old",
        created_at="2026-11-20T10:00:00Z",
    )
    harness.api.add_payout(
        payout_id="py_new",
        payee_id="payee_1",
        amount_in_usdc=5_000_000,
        receipt_id="rcpt_1",
        created_at="2026-11-27T10:00:00Z",
    )

    harness.send("/status")

    text = harness.transport.sent_texts()[-1]
    assert "Last payout" in text
    assert "Settled" in text
    assert "5.00 USDC" in text
    assert "Ada" in text
    assert "https://nr.test/r/rcpt_1" in text


def test_status_without_payouts():
    harness = linked_harness()

    harness.send("/status")

    assert "No payouts yet." in harness.transport.sent_texts()[-1]


def test_status_api_failure_is_typed():
    harness = linked_harness()
    harness.api.fail("list_payouts", "CHAIN_UNAVAILABLE", "down")

    harness.send("/status")

    text = harness.transport.sent_texts()[-1]
    assert "Status unavailable." in text
    assert "Code: CHAIN_UNAVAILABLE" in text
    assert "No money moved." in text


def test_receipt_links_the_last_receipt():
    harness = linked_harness()
    harness.api.add_payout(
        payout_id="py_1",
        payee_id="payee_1",
        amount_in_usdc=5_000_000,
        receipt_id="rcpt_42",
    )

    harness.send("/receipt")

    assert "https://nr.test/r/rcpt_42" in harness.transport.sent_texts()[-1]


def test_receipt_without_one():
    harness = linked_harness()

    harness.send("/receipt")

    assert "No receipt yet." in harness.transport.sent_texts()[-1]


# ----------------------------------------------------------------------- rules
def test_rules_show_the_active_signed_rule():
    harness = linked_harness()
    harness.api.rules.append(dict(SAMPLE_RULE))

    harness.send("/rules")

    text = harness.transport.sent_texts()[-1]
    assert "Your rules" in text
    assert "Per payout: 5.00 USDC" in text
    assert "Per week: 20.00 USDC" in text
    assert f"Minimum rate: {fmt.format_rate(RATE_MICRO - 1_000_000)}" in text
    assert "Ask me above: 10.00 USDC" in text
    assert "Expires:" in text
    assert "Payees allowed: 2" in text
    assert not [call for call in harness.api.calls if call[0] == "config"]


def test_rules_without_a_signed_rule_sends_to_the_web_app():
    harness = linked_harness()

    harness.send("/rules")

    text = harness.transport.sent_texts()[-1]
    assert "No rules yet — create and sign them in the web app" in text
    assert "5.00 USDC" not in text
    assert "20.00 USDC" not in text
    assert not [call for call in harness.api.calls if call[0] == "config"]
    markup = harness.transport.sent_markup()[-1]
    button = markup["inline_keyboard"][0][0]
    assert button["text"] == "Create rules in the web app"
    assert button["url"] == "https://nr.test/app#rules"


def test_rules_api_failure_is_typed_and_does_not_show_config_caps():
    harness = linked_harness()
    harness.api.fail("get_rules", "CHAIN_UNAVAILABLE", "down")

    harness.send("/rules")

    text = harness.transport.sent_texts()[-1]
    assert "Rules unavailable." in text
    assert "Code: CHAIN_UNAVAILABLE" in text
    assert "No money moved." in text
    assert "5.00 USDC" not in text
    assert not [call for call in harness.api.calls if call[0] == "config"]


def test_pay_without_signed_rules_shows_the_typed_message_and_link():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.api.fail("create_quote", "RULES_REQUIRED", "rules required")

    harness.send("/pay 5 Ada")

    text = harness.transport.sent_texts()[-1]
    assert "Rules required." in text
    assert "Code: RULES_REQUIRED" in text
    assert "Payout failed." not in text
    assert "No money moved." in text
    markup = harness.transport.sent_markup()[-1]
    assert markup["inline_keyboard"][0][0]["url"] == "https://nr.test/app#rules"


# --------------------------------------------------------------------- payday
def _payday_harness():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    harness.api.add_payee(
        "Bola", "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU", payee_id="payee_2"
    )
    harness.api.add_payout(
        payout_id="py_1",
        payee_id="payee_1",
        amount_in_usdc=5_000_000,
        created_at="2026-11-20T10:00:00Z",
    )
    harness.api.add_payout(
        payout_id="py_2",
        payee_id="payee_2",
        amount_in_usdc=10_000_000,
        created_at="2026-11-21T10:00:00Z",
    )
    return harness


def test_payday_quotes_each_payee_at_the_last_amount():
    harness = _payday_harness()

    harness.send("/payday")

    quote_calls = [call for call in harness.api.calls if call[0] == "create_quote"]
    assert quote_calls == [
        ("create_quote", WALLET_A, "payee_1", 5_000_000),
        ("create_quote", WALLET_A, "payee_2", 10_000_000),
    ]
    text = harness.transport.sent_texts()[-1]
    assert "Payday — 2 payouts" in text
    assert f"Ada — 5.00 USDC → {fmt.format_ngn(cngn_for(5_000_000))}" in text
    assert f"Bola — 10.00 USDC → {fmt.format_ngn(cngn_for(10_000_000))}" in text
    assert f"Total: 15.00 USDC → {fmt.format_ngn(cngn_for(15_000_000))}" in text

    markup = harness.transport.sent_markup()[-1]
    confirm = quote_button(markup, "Pay 2 payouts")
    assert confirm.startswith("payday:")


def test_payday_confirm_pays_every_line_and_reports_receipts():
    harness = _payday_harness()
    harness.send("/payday")
    token = quote_button(harness.transport.sent_markup()[-1], "Pay 2 payouts").split(":")[
        1
    ]

    harness.callback(f"payday:{token}")

    payout_calls = [call for call in harness.api.calls if call[0] == "create_payout"]
    assert len(payout_calls) == 2
    assert all(call[3] is True for call in payout_calls)
    summary = harness.transport.edited_texts()[-1]
    assert "Payday done." in summary
    assert "Paid: 2" in summary
    assert "https://nr.test/r/rcpt_1" in summary
    assert "https://nr.test/r/rcpt_2" in summary
    assert harness.transport.edited_markup()[-1] == {"inline_keyboard": []}

    # The session is single-use.
    harness.callback(f"payday:{token}")
    assert len([call for call in harness.api.calls if call[0] == "create_payout"]) == 2


def test_payday_without_dev_mode_hands_out_one_sign_link_per_payout():
    config = TelegramConfig(
        bot_token="test-token",
        api_url="http://127.0.0.1:8790",
        public_url="https://nr.test",
        dev_mode=False,
        rate_capacity=100,
        rate_refill_seconds=0.001,
    )
    harness = _payday_harness()
    harness.config = config
    harness.app.config = config
    harness.api.payout_status = "built"
    harness.api.unsigned_tx = "base64-partial"

    harness.send("/payday")
    token = quote_button(harness.transport.sent_markup()[-1], "Pay 2 payouts").split(":")[
        1
    ]
    harness.callback(f"payday:{token}")

    text = harness.transport.edited_texts()[-1]
    assert "Payday ready to sign." in text
    assert "https://nr.test/app/sign/py_" in text
    assert "No money moved." in text
    markup = harness.transport.edited_markup()[-1]
    buttons = [row[0] for row in markup["inline_keyboard"]]
    assert buttons[0]["text"] == "Sign Ada"
    assert buttons[0]["url"].startswith("https://nr.test/app/sign/py_")
    assert len(buttons) == 2
    # The bot now watches both payouts for settlement.
    assert len(harness.app.pending_signs) == 2


def test_pending_sign_is_reported_back_to_telegram_when_it_settles():
    config = TelegramConfig(
        bot_token="test-token",
        api_url="http://127.0.0.1:8790",
        public_url="https://nr.test",
        dev_mode=False,
        rate_capacity=100,
        rate_refill_seconds=0.001,
    )
    harness = _payday_harness()
    harness.config = config
    harness.app.config = config
    harness.api.payout_status = "built"
    harness.api.unsigned_tx = "base64-partial"

    harness.send("/payday")
    token = quote_button(harness.transport.sent_markup()[-1], "Pay 2 payouts").split(":")[
        1
    ]
    harness.callback(f"payday:{token}")
    assert len(harness.app.pending_signs) == 2

    # Nothing to report while the payouts are still unsigned.
    assert harness.app.poll_pending_signs() == 0

    # The web app signs and submits; the next poll sends the receipt back.
    first = harness.api.payouts[-2]
    first["status"] = "settled"
    first["txid"] = "tx_signed"
    first["receipt_id"] = "rcpt_live"
    assert harness.app.poll_pending_signs() == 1
    text = harness.transport.sent_texts()[-1]
    assert "Paid" in text
    assert "https://nr.test/r/rcpt_live" in text
    assert len(harness.app.pending_signs) == 1

    # A failure is reported too, and is not repeated.
    second = harness.api.payouts[-1]
    second["status"] = "failed"
    second["error_code"] = "CHAIN_ERROR"
    assert harness.app.poll_pending_signs() == 1
    assert "Code: CHAIN_ERROR" in harness.transport.sent_texts()[-1]
    assert harness.app.poll_pending_signs() == 0


def test_payday_cancel_does_not_pay():
    harness = _payday_harness()
    harness.send("/payday")
    token = quote_button(harness.transport.sent_markup()[-1], "Pay 2 payouts").split(":")[
        1
    ]

    harness.callback(f"payday_cancel:{token}")

    assert "Cancelled." in harness.transport.edited_texts()[-1]
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


def test_payday_without_history_explains_itself():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)

    harness.send("/payday")

    assert "No payday amounts yet." in harness.transport.sent_texts()[-1]
    assert "No money moved." in harness.transport.sent_texts()[-1]


def test_payday_quote_failure_stops_before_any_payout():
    harness = _payday_harness()
    harness.api.fail("create_quote", "OVER_CAP", "over the cap")

    harness.send("/payday")

    text = harness.transport.sent_texts()[-1]
    assert "OVER_CAP" in text
    assert "No money moved." in text
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


def test_payday_without_signed_rules_shows_the_typed_message_and_link():
    harness = _payday_harness()
    harness.api.fail("create_quote", "RULES_REQUIRED", "rules required")

    harness.send("/payday")

    text = harness.transport.sent_texts()[-1]
    assert "Rules required." in text
    assert "Code: RULES_REQUIRED" in text
    assert "No money moved." in text
    assert "Payout failed." not in text
    markup = harness.transport.sent_markup()[-1]
    assert markup["inline_keyboard"][0][0]["url"] == "https://nr.test/app#rules"
    assert not any(call[0] == "create_payout" for call in harness.api.calls)


def test_payday_confirm_when_rules_changed_shows_the_link_not_a_failure():
    harness = _payday_harness()
    harness.send("/payday")
    token = quote_button(harness.transport.sent_markup()[-1], "Pay 2 payouts").split(":")[
        1
    ]
    harness.api.payout_error = ApiError("RULES_REQUIRED", "rules required")

    harness.callback(f"payday:{token}")

    edited = harness.transport.edited_texts()[-1]
    assert "Code: RULES_REQUIRED" in edited
    assert "No money moved." in edited
    assert harness.transport.edited_markup()[-1]["inline_keyboard"][0][0][
        "url"
    ] == "https://nr.test/app#rules"


def test_deprecated_helper_shape_still_works():
    # A tiny guard against accidental signature drift in the public API.
    harness = make_harness()
    harness.app.handle_update(message_update(77, "/help", user_id=USER))
    assert "NairaRail commands" in harness.transport.sent_texts()[-1]
    assert callback_update(78, "cancel:q_1")["callback_query"]["data"] == "cancel:q_1"


def test_vault_shows_the_configured_mandate():
    harness = linked_harness()

    harness.send("/vault")

    text = harness.transport.sent_texts()[-1]
    assert "Mandate vault." in text
    assert "Configured: yes" in text
    assert "7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8" in text
    assert "Use /auto" in text


def test_auto_confirms_then_pays_from_the_vault():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)

    harness.send("/auto 0.10 Ada")

    card = harness.transport.sent_texts()[-1]
    assert "Vault payout" in card
    assert "0.10 USDC to Ada" in card
    token = quote_button(
        harness.transport.sent_markup()[-1], "Run vault payout"
    ).split(":")[1]

    harness.callback(f"autopay:{token}")

    assert ("vault_pay", WALLET_A, "payee_1", 100_000) in harness.api.calls
    paid = harness.transport.edited_texts()[-1]
    assert "Vault paid ✅" in paid
    assert "vault_tx_1" in paid
    assert "https://nr.test/r/rcpt_vault_1" in paid


def test_auto_cancel_does_not_pay():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/auto 0.10 Ada")
    token = quote_button(
        harness.transport.sent_markup()[-1], "Run vault payout"
    ).split(":")[1]

    harness.callback(f"autopay_cancel:{token}")

    assert not any(call[0] == "vault_pay" for call in harness.api.calls)
