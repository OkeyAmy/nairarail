"""Wallet connect, menu, receipts, settings, approvals and cancel.

Every test drives ``TelegramApp`` through the fake Bot API and the fake
NairaRail API in ``telegram_support``. The link endpoints are faked from the B9
contract (``/v1/link/code``, ``/v1/link/status``, ``/link?code=``), so these
tests do not depend on B9's router existing yet.
"""

from __future__ import annotations

import httpx

from backend.telegram import format as fmt
from backend.telegram.bot import TelegramBot
from backend.telegram.config import TelegramConfig
from backend.telegram.handlers import (
    ApiError,
    HttpApiClient,
    LinkClient,
)
from backend.telegram.notify import TelegramNotifier
from telegram_support import (
    OTHER_CHAT,
    OTHER_USER,
    RATE_MICRO,
    SAMPLE_RULE,
    USER,
    WALLET_A,
    WALLET_B,
    callback_update,
    make_harness,
    message_update,
)


def linked_harness(**kwargs):
    harness = make_harness(**kwargs)
    harness.store.link(USER, WALLET_A)
    return harness


def button(markup: dict, label: str) -> dict:
    for row in markup["inline_keyboard"]:
        for item in row:
            if item["text"] == label:
                return item
    raise AssertionError(f"no {label} button in {markup}")


def buttons(markup: dict) -> list[dict]:
    return [item for row in markup["inline_keyboard"] for item in row]


def only_code(harness) -> str:
    codes = list(harness.api.link_codes)
    assert len(codes) == 1, codes
    return codes[0]


# ------------------------------------------------------------------- /connect
def test_connect_mints_a_code_and_shows_the_web_link():
    harness = make_harness()

    harness.send("/connect")

    code = only_code(harness)
    assert ("create_link_code", USER) in harness.api.calls
    text = harness.transport.sent_texts()[-1]
    assert f"https://nr.test/link?code={code}" in text
    assert f"Code: {code}" in text
    assert "Expires: in 10m 00s" in text
    assert "never sees your private key" in text

    markup = harness.transport.sent_markup()[-1]
    open_button = button(markup, "Open wallet link")
    assert open_button["url"] == f"https://nr.test/link?code={code}"
    check = button(markup, "Check connection")
    assert check["callback_data"] == f"connect:check:{code}"
    assert harness.store.get(USER) is None


def test_connect_reuses_a_live_code_instead_of_minting_more():
    harness = make_harness()

    harness.send("/connect")
    harness.send("/connect")

    assert len([c for c in harness.api.calls if c[0] == "create_link_code"]) == 1
    first, second = harness.transport.sent_texts()[-2:]
    assert f"Code: {only_code(harness)}" in first
    assert f"Code: {only_code(harness)}" in second


def test_connect_already_linked_asks_for_relink():
    harness = linked_harness()

    harness.send("/connect")

    text = harness.transport.sent_texts()[-1]
    assert "Wallet already linked" in text
    assert "relink" in text
    assert not [c for c in harness.api.calls if c[0] == "create_link_code"]


def test_connect_relink_mints_a_new_code():
    harness = linked_harness()

    harness.send("/connect relink")

    assert [c for c in harness.api.calls if c[0] == "create_link_code"]
    text = harness.transport.sent_texts()[-1]
    assert "Signing a new wallet replaces it." in text
    assert f"Currently linked: {WALLET_A[:4]}…{WALLET_A[-4:]}" in text


def test_connect_without_the_internal_token_is_typed_and_does_not_fake_it():
    harness = make_harness()
    harness.api.fail("create_link_code", "NOT_CONFIGURED")

    harness.send("/connect")

    text = harness.transport.sent_texts()[-1]
    assert "Wallet linking is unavailable." in text
    assert "Code: NOT_CONFIGURED" in text
    assert "NR_BOT_INTERNAL_TOKEN" in text
    assert "No money moved." in text
    assert not harness.api.link_codes


def test_connect_service_failure_is_typed():
    harness = make_harness()
    harness.api.fail("create_link_code", "CHAIN_UNAVAILABLE")

    harness.send("/connect")

    text = harness.transport.sent_texts()[-1]
    assert "Code: CHAIN_UNAVAILABLE" in text
    assert "No money moved." in text


# ---------------------------------------------------------- check connection
def test_check_before_signing_keeps_the_chat_unlinked():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers and "Not linked yet" in answers[-1]["text"]
    assert ("link_status", code) in harness.api.calls


def test_check_after_signing_links_the_wallet_and_confirms():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)
    harness.api.complete_link(code, WALLET_B)

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) == WALLET_B
    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers[-1]["text"] == "Wallet linked"
    edited = harness.transport.edited_texts()[-1]
    assert "Wallet linked." in edited
    assert "This bot still holds no key" in edited
    assert button(harness.transport.edited_markup()[-1], "Settings")


def test_check_with_a_code_from_another_chat_is_refused():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)
    harness.api.complete_link(code, WALLET_B)

    harness.callback(f"connect:check:{code}", user_id=OTHER_USER, chat_id=OTHER_CHAT)

    assert harness.store.get(OTHER_USER) is None
    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers[-1]["show_alert"] is True
    assert "not available in this chat" in answers[-1]["text"]


def test_expired_code_is_reported_and_offers_a_new_one():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)

    harness.clock.advance(601)
    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    assert not [c for c in harness.api.calls if c[0] == "link_status"]
    edited = harness.transport.edited_texts()[-1]
    assert "Code: LINK_EXPIRED" in edited
    assert "No money moved." in edited
    assert button(harness.transport.edited_markup()[-1], "New link code")


def test_new_code_button_replaces_the_old_code():
    harness = make_harness()
    harness.send("/connect")
    old_code = only_code(harness)

    harness.callback("connect:new")

    new_codes = [code for code in harness.api.link_codes if code != old_code]
    assert len(new_codes) == 1
    assert old_code not in harness.app.connects
    assert f"Code: {new_codes[0]}" in harness.transport.edited_texts()[-1]


def test_check_after_a_restart_confirms_a_mirrored_wallet():
    harness = make_harness()
    harness.api.complete_link("ABC123", WALLET_B)
    # B9 mirrors the verified wallet into telegram_links, so the bot already
    # knows it even though its in-memory code cache is gone.
    harness.store.link(USER, WALLET_B)

    harness.callback("connect:check:ABC123")

    assert harness.store.get(USER) == WALLET_B
    assert "Wallet linked." in harness.transport.edited_texts()[-1]


def test_a_code_minted_for_another_user_cannot_be_claimed_after_a_restart():
    harness = make_harness()
    code = harness.api.create_link_code(OTHER_USER)["code"]
    harness.api.complete_link(code, WALLET_B)
    harness.app.connects.clear()  # the bot restarted and lost its cache

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers[-1]["show_alert"] is True
    assert "not available in this chat" in answers[-1]["text"]


def test_an_unsigned_relink_code_does_not_confirm_the_old_wallet():
    harness = linked_harness()
    harness.send("/connect relink")
    code = only_code(harness)
    # B9 reports whatever wallet the owner already has, so `linked` alone is not
    # proof this code was signed.
    harness.api.link_codes[code]["wallet"] = WALLET_A

    harness.callback(f"connect:check:{code}")

    answers = harness.transport.payloads("answerCallbackQuery")
    assert "Not linked yet" in answers[-1]["text"]
    assert harness.store.get(USER) == WALLET_A


def test_server_side_expiry_is_reported_even_when_the_cache_is_live():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)
    harness.api.link_codes[code]["expired"] = True

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    assert "Code: LINK_EXPIRED" in harness.transport.edited_texts()[-1]


def test_unknown_code_is_typed():
    harness = make_harness()

    harness.callback("connect:check:ZZZZ9999")

    assert harness.store.get(USER) is None
    assert "Code: NOT_FOUND" in harness.transport.edited_texts()[-1]
    answers = harness.transport.payloads("answerCallbackQuery")
    assert "not recognised" in answers[-1]["text"]




def test_check_status_failure_is_typed():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)
    harness.api.fail("link_status", "CHAIN_UNAVAILABLE")

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    edited = harness.transport.edited_texts()[-1]
    assert "Code: CHAIN_UNAVAILABLE" in edited
    assert "No money moved." in edited
    answers = harness.transport.payloads("answerCallbackQuery")
    assert "Check failed" in answers[-1]["text"]


def test_bad_wallet_from_the_link_service_is_rejected():
    harness = make_harness()
    harness.send("/connect")
    code = only_code(harness)
    harness.api.complete_link(code, "not-a-wallet")

    harness.callback(f"connect:check:{code}")

    assert harness.store.get(USER) is None
    assert "does not look like a Solana address" in harness.transport.edited_texts()[-1]


# ------------------------------------------------------------------ /pay gate
def test_pay_unlinked_points_at_connect_not_a_generic_error():
    harness = make_harness()

    harness.send("/pay 5 Ada")

    text = harness.transport.sent_texts()[-1]
    assert "/connect" in text
    assert "No wallet linked" in text
    assert "Code: AUTH" in text
    assert "No money moved." in text
    assert not harness.api.calls


def test_pay_without_a_link_offers_a_connect_button():
    harness = make_harness()

    harness.send("/pay 5 Ada")

    text = harness.transport.sent_texts()[-1]
    assert "/connect" in text
    assert "typing an address is not enough" in text
    assert "Code: AUTH" in text
    assert "No money moved." in text
    markup = harness.transport.sent_markup()[-1]
    assert button(markup, "Connect a wallet")["callback_data"] == "menu:connect"
    assert not harness.api.calls


def test_every_linked_command_prompts_connect_with_a_button():
    for command in ("/pay 5 Ada", "/payday", "/status", "/receipt", "/receipts", "/rules"):
        harness = make_harness()

        harness.send(command)

        text = harness.transport.sent_texts()[-1]
        assert "No wallet linked yet." in text, command
        assert "/connect" in text, command
        assert "No money moved." in text, command
        markup = harness.transport.sent_markup()[-1]
        assert button(markup, "Connect a wallet")["callback_data"] == "menu:connect"
        assert not harness.api.calls, command


def test_connect_button_runs_the_web_link_flow():
    harness = make_harness()

    harness.send("/status")
    harness.callback("menu:connect")

    assert [c for c in harness.api.calls if c[0] == "create_link_code"]
    assert "https://nr.test/link?code=" in harness.transport.sent_texts()[-1]


# ----------------------------------------------------------------------- /menu
def test_menu_lists_every_action_as_a_button():
    harness = make_harness()

    harness.send("/menu")

    markup = harness.transport.sent_markup()[-1]
    labels = [item["text"] for item in buttons(markup)]
    assert labels == [
        "Pay",
        "Payday",
        "Status",
        "Receipts",
        "Rules",
        "Settings",
        "Help",
    ]
    data = {item["callback_data"] for item in buttons(markup)}
    assert data == {
        "menu:pay",
        "menu:payday",
        "menu:status",
        "menu:receipts",
        "menu:rules",
        "menu:settings",
        "menu:help",
    }
    assert "Wallet: not linked" in harness.transport.sent_texts()[-1]


def test_menu_home_redraws_the_menu_in_place():
    harness = make_harness()

    harness.callback("menu:home")

    assert "NairaRail menu" in harness.transport.edited_texts()[-1]
    assert button(harness.transport.edited_markup()[-1], "Settings")


def test_menu_pay_explains_the_syntax_without_a_quote():
    harness = linked_harness()

    harness.callback("menu:pay")

    text = harness.transport.sent_texts()[-1]
    assert "/pay <amount> [payee]" in text
    assert not [c for c in harness.api.calls if c[0] == "create_quote"]


def test_menu_pay_unlinked_prompts_connect():
    harness = make_harness()

    harness.callback("menu:pay")

    text = harness.transport.sent_texts()[-1]
    assert "/connect" in text
    assert "No wallet linked" in text
    assert "No money moved." in text


def test_menu_routes_to_status_receipts_and_help():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    harness.api.add_payout(
        payout_id="py_1",
        payee_id="payee_1",
        amount_in_usdc=5_000_000,
        receipt_id="rcpt_9",
    )

    harness.callback("menu:status")
    assert "Last payout" in harness.transport.sent_texts()[-1]

    harness.callback("menu:receipts")
    assert "https://nr.test/r/rcpt_9" in harness.transport.sent_texts()[-1]

    harness.callback("menu:help")
    assert "NairaRail commands" in harness.transport.sent_texts()[-1]


def test_menu_settings_opens_settings():
    harness = linked_harness()

    harness.callback("menu:settings")

    text = harness.transport.sent_texts()[-1]
    assert text.startswith("Settings")
    assert f"Wallet: {WALLET_A[:4]}…{WALLET_A[-4:]}" in text


def test_unknown_menu_action_is_answered():
    harness = make_harness()

    harness.callback("menu:frobnicate")

    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers[-1]["text"] == "Unknown action."


def test_menu_payday_still_quotes():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    harness.api.add_payout(
        payout_id="py_1", payee_id="payee_1", amount_in_usdc=5_000_000
    )

    harness.callback("menu:payday")

    assert "Payday — 1 payout" in harness.transport.sent_texts()[-1]


# ------------------------------------------------------------------- /receipts
def test_receipts_lists_the_last_five_with_links():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    for index in range(7):
        harness.api.add_payout(
            payout_id=f"py_{index}",
            payee_id="payee_1",
            amount_in_usdc=1_000_000,
            receipt_id=f"rcpt_{index}",
            created_at=f"2026-11-{10 + index:02d}T10:00:00Z",
        )

    harness.send("/receipts")

    text = harness.transport.sent_texts()[-1]
    assert "Receipts — last 5" in text
    urls = [line.strip() for line in text.splitlines() if "/r/" in line]
    assert len(urls) == 5
    assert all(f"rcpt_{index}" in " ".join(urls) for index in range(2, 7))
    assert "rcpt_0" not in text and "rcpt_1" not in text
    assert "Ada" in text
    assert fmt.format_ngn(harness.api.out_for(1_000_000)) in text


def test_receipts_without_any_is_not_an_error():
    harness = linked_harness()

    harness.send("/receipts")

    assert "No receipts yet." in harness.transport.sent_texts()[-1]


def test_receipts_api_failure_is_typed():
    harness = linked_harness()
    harness.api.fail("list_payouts", "CHAIN_UNAVAILABLE")

    harness.send("/receipts")

    text = harness.transport.sent_texts()[-1]
    assert "Receipts unavailable." in text
    assert "Code: CHAIN_UNAVAILABLE" in text
    assert "No money moved." in text


# ------------------------------------------------------------------- /settings
def test_settings_shows_the_payers_signed_limits_not_the_desk_defaults():
    harness = linked_harness()
    rule = dict(SAMPLE_RULE)
    rule.update(per_payout_cap_usdc=7_000_000, weekly_cap_usdc=30_000_000)
    harness.api.rules.append(rule)

    harness.send("/settings")

    text = harness.transport.sent_texts()[-1]
    assert f"Wallet: {WALLET_A[:4]}…{WALLET_A[-4:]}" in text
    assert "Rate source: GET /v1/rate (live source)" in text
    assert "Limits: 7.00 USDC per payout · 30.00 USDC per week" in text
    assert "5.00 USDC" not in text and "20.00 USDC" not in text
    assert "Notifications: on" in text
    assert "Language: English" in text
    markup = harness.transport.sent_markup()[-1]
    assert button(markup, "Notifications: on")["callback_data"] == "settings:notify"
    assert button(markup, "Back to menu")["callback_data"] == "menu:home"


def test_settings_without_signed_rules_never_shows_config_caps():
    harness = linked_harness()

    harness.send("/settings")

    text = harness.transport.sent_texts()[-1]
    assert "Limits: not set — create and sign rules in the web app" in text
    assert "5.00 USDC" not in text
    assert "20.00 USDC" not in text
    assert not [call for call in harness.api.calls if call[0] == "config"]
    assert ("get_rules", USER, WALLET_A) in harness.api.auth_calls


def test_settings_unlinked_offers_a_link_button():
    harness = make_harness()

    harness.send("/settings")

    text = harness.transport.sent_texts()[-1]
    assert "Wallet: not linked" in text
    assert button(harness.transport.sent_markup()[-1], "Link a wallet")


def test_notification_toggle_is_stored_and_silences_the_notifier():
    harness = linked_harness()
    notifier = TelegramNotifier(harness.bot, harness.store, harness.config)

    harness.callback("settings:notify")

    assert harness.store.notifications_enabled(USER) is False
    assert "Notifications: off" in harness.transport.edited_texts()[-1]
    event = {
        "type": "payout.settled",
        "payer": WALLET_A,
        "amount_in_usdc": 1_000_000,
        "amount_out_cngn": 1_400_000_000,
    }
    before = len(harness.transport.sent_texts())
    assert notifier.notify(event) == 0
    assert len(harness.transport.sent_texts()) == before

    harness.callback("settings:notify")
    assert harness.store.notifications_enabled(USER) is True
    assert notifier.notify(event) == 1


def test_language_toggle_is_honest_about_english_only():
    harness = linked_harness()

    harness.callback("settings:lang")

    assert harness.store.language(USER) == "en"
    answers = harness.transport.payloads("answerCallbackQuery")
    assert "Only English" in answers[-1]["text"]
    assert answers[-1]["show_alert"] is True


# -------------------------------------------------------------------- /approve
def test_approve_without_an_id_shows_usage():
    harness = linked_harness()

    harness.send("/approve")

    text = harness.transport.sent_texts()[-1]
    assert "Usage: /approve <payout_id>" in text
    assert "No money moved." in text


def test_approve_is_typed_as_not_enabled_by_default():
    harness = linked_harness()

    harness.send("/approve py_held")

    text = harness.transport.sent_texts()[-1]
    assert "Approval is not enabled" in text
    assert "Code: APPROVAL_FLOW_DISABLED" in text
    assert "py_held" in text
    assert "No money moved." in text
    assert not [c for c in harness.api.calls if c[0] == "approve_payout"]


def test_approve_is_not_faked_when_the_api_lacks_the_endpoint():
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        dev_mode=True,
        approvals_enabled=True,
        rate_capacity=100,
    )
    harness = linked_harness(config=config)
    harness.api.approve_supported = False

    harness.send("/approve py_held")

    assert [c for c in harness.api.calls if c[0] == "approve_payout"]
    text = harness.transport.sent_texts()[-1]
    assert "Code: APPROVAL_FLOW_DISABLED" in text
    assert "No money moved." in text


def test_approve_releases_a_held_payout_when_enabled():
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        dev_mode=True,
        approvals_enabled=True,
        rate_capacity=100,
    )
    harness = linked_harness(config=config)
    harness.api.add_payout(
        payout_id="py_held",
        payee_id="payee_1",
        amount_in_usdc=5_000_000,
        status="held",
        error_code="RATE_TOO_LOW",
    )

    harness.send("/approve py_held")

    calls = [c for c in harness.api.calls if c[0] == "approve_payout"]
    assert calls == [("approve_payout", WALLET_A, "py_held")]
    text = harness.transport.sent_texts()[-1]
    assert "Paid ✅" in text
    assert "https://nr.test/r/rcpt_py_held" in text


def test_approve_callback_uses_the_same_gate():
    harness = linked_harness()

    harness.callback("approve:py_held")

    text = harness.transport.sent_texts()[-1]
    assert "Code: APPROVAL_FLOW_DISABLED" in text
    assert not [c for c in harness.api.calls if c[0] == "approve_payout"]


def test_approve_failure_is_typed_and_says_no_money_moved():
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        dev_mode=True,
        approvals_enabled=True,
        rate_capacity=100,
    )
    harness = linked_harness(config=config)
    harness.api.approve_error = ApiError("CHAIN_ERROR", "rpc said no")

    harness.send("/approve py_held")

    text = harness.transport.sent_texts()[-1]
    assert "Code: CHAIN_ERROR" in text
    assert "No money moved." in text


def test_unknown_outcome_approval_says_do_not_retry():
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        dev_mode=True,
        approvals_enabled=True,
        rate_capacity=100,
    )
    harness = linked_harness(config=config)
    harness.api.approve_error = ApiError("UNKNOWN_OUTCOME", "post-send read failed")

    harness.send("/approve py_held")

    text = harness.transport.sent_texts()[-1]
    assert "Code: UNKNOWN_OUTCOME" in text
    assert "Do not retry." in text
    assert "No money moved." in text


# --------------------------------------------------------------------- /cancel
def test_cancel_discards_the_pending_quote():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = button(harness.transport.sent_markup()[-1], "Confirm")[
        "callback_data"
    ].split(":")[1]

    harness.send("/cancel")

    assert "Cancelled 1 pending quote." in harness.transport.sent_texts()[-1]
    assert "No money moved." in harness.transport.sent_texts()[-1]
    harness.callback(f"pay:{quote_id}")
    assert not [c for c in harness.api.calls if c[0] == "create_payout"]


def test_cancel_with_nothing_pending_is_typed():
    harness = linked_harness()

    harness.send("/cancel")

    text = harness.transport.sent_texts()[-1]
    assert "No quote or draft to cancel" in text
    assert "Code: NOT_FOUND" in text
    assert "No money moved." in text


def test_cancel_clears_a_payday_draft():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B, payee_id="payee_1")
    harness.api.add_payout(
        payout_id="py_1", payee_id="payee_1", amount_in_usdc=5_000_000
    )
    harness.send("/payday")
    token = button(harness.transport.sent_markup()[-1], "Pay 1 payout")[
        "callback_data"
    ].split(":")[1]

    harness.send("/cancel")

    harness.callback(f"payday:{token}")
    answers = harness.transport.payloads("answerCallbackQuery")
    assert "no longer available" in answers[-1]["text"]
    assert not [c for c in harness.api.calls if c[0] == "create_payout"]


# ------------------------------------------------------------------ rate limit
def test_rate_limit_covers_the_new_callbacks():
    harness = make_harness()
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        rate_capacity=1,
        rate_refill_seconds=1000.0,
    )
    bot = TelegramBot(harness.bot, harness.app, config, clock=lambda: 0.0)

    bot.dispatch(message_update(1, "/connect"))
    bot.dispatch(callback_update(2, "connect:check:LK0001"))

    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers and answers[-1]["text"] == "Slow down a moment."
    assert answers[-1]["show_alert"] is True
    assert not [c for c in harness.api.calls if c[0] == "link_status"]


# ------------------------------------------------------------------ rate source
def test_settings_rate_source_follows_config():
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        rate_source="GET /v1/config",
        rate_capacity=100,
    )
    harness = linked_harness(config=config)

    harness.send("/settings")

    assert "Rate source: GET /v1/config" in harness.transport.sent_texts()[-1]
    assert fmt.format_rate(RATE_MICRO)  # the fake rate is still the API's


# ------------------------------------------------------- real link HTTP client
def test_link_client_uses_the_bot_token_and_the_contract_paths():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/link/code":
            return httpx.Response(
                200,
                json={
                    "code": "A1B2C3",
                    "url": "https://nr.test/link?code=A1B2C3",
                    "expires_at": 1_800_000_000,
                },
            )
        return httpx.Response(200, json={"linked": True, "wallet": WALLET_B})

    client = LinkClient(
        "http://api.test",
        "internal-secret-value",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    code = client.create_link_code(USER)
    status = client.link_status("A1B2C3", telegram_user_id=USER)

    assert code["code"] == "A1B2C3"
    assert status == {"linked": True, "wallet": WALLET_B}
    assert [request.url.path for request in seen] == [
        "/v1/link/code",
        "/v1/link/status",
    ]
    assert all(
        request.headers["X-Bot-Token"] == "internal-secret-value" for request in seen
    )
    assert all(
        request.headers["X-Telegram-User"] == str(USER) for request in seen
    )
    assert seen[1].url.params["code"] == "A1B2C3"
    assert "internal-secret-value" not in repr(client)


def test_link_client_refuses_to_call_without_the_internal_token():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("must not make a request without a token")

    client = LinkClient(
        "http://api.test",
        "",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    try:
        client.create_link_code(USER)
    except ApiError as exc:
        assert exc.code == "NOT_CONFIGURED"
    else:  # pragma: no cover - the assertion above is the point
        raise AssertionError("expected NOT_CONFIGURED")


def test_approve_endpoint_absence_is_typed_not_faked():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(405, json={"detail": "Method Not Allowed"})

    api = HttpApiClient(
        "http://api.test",
        bot_token="bot-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    try:
        api.approve_payout(WALLET_A, "py_1", telegram_user_id=USER)
    except ApiError as exc:
        assert exc.code == "APPROVAL_FLOW_DISABLED"
    else:  # pragma: no cover
        raise AssertionError("a missing endpoint must not look like success")


def test_approve_keeps_a_real_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"ok": False, "code": "NOT_FOUND", "message": "no such payout"}
        )

    api = HttpApiClient(
        "http://api.test",
        bot_token="bot-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    try:
        api.approve_payout(WALLET_A, "py_missing", telegram_user_id=USER)
    except ApiError as exc:
        assert exc.code == "NOT_FOUND"
    else:  # pragma: no cover
        raise AssertionError("expected NOT_FOUND")


# ------------------------------------------------------- bot API auth headers
def test_money_api_headers_are_bot_and_telegram_identity_not_dev_payer():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/quotes":
            return httpx.Response(200, json={"id": "q_1"})
        return httpx.Response(200, json=[])

    api = HttpApiClient(
        "http://api.test",
        bot_token="bot-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    api.create_quote(WALLET_A, "payee_1", 5_000_000, telegram_user_id=USER)
    api.list_payouts(WALLET_A, telegram_user_id=USER)
    api.desk_state(telegram_user_id=USER)

    assert [request.url.path for request in seen] == [
        "/v1/quotes",
        "/v1/payouts",
        "/v1/desk/state",
    ]
    for request in seen:
        assert request.headers["X-Bot-Token"] == "bot-secret"
        assert request.headers["X-Telegram-User"] == str(USER)
        assert "X-Dev-Payer" not in request.headers
        assert "Authorization" not in request.headers

    assert seen[0].headers["X-Payer"] == WALLET_A
    assert seen[1].headers["X-Payer"] == WALLET_A
    assert "X-Payer" not in seen[2].headers
    assert "bot-secret" not in repr(api)


def test_linked_flows_pass_the_telegram_identity_to_the_api():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_B)
    harness.send("/pay 5 Ada")
    quote_id = button(harness.transport.sent_markup()[-1], "Confirm")[
        "callback_data"
    ].split(":")[1]

    harness.callback(f"pay:{quote_id}")
    harness.send("/rate")
    harness.send("/receipts")

    assert ("create_quote", USER, WALLET_A) in harness.api.auth_calls
    assert ("create_payout", USER, WALLET_A) in harness.api.auth_calls
    assert ("list_payees", USER, WALLET_A) in harness.api.auth_calls
    assert ("list_payouts", USER, WALLET_A) in harness.api.auth_calls
    assert ("rate", USER, None) in harness.api.auth_calls
    # Every call carries the chat identity; none relies on a typed address.
    assert all(user_id == USER for _, user_id, _ in harness.api.auth_calls)

