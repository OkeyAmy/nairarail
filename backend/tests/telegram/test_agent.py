"""The conversational agent in Telegram: /agent, free text, confirmations.

Every test uses the fake Bot API and the fake NairaRail API. No model call and
no network: the fake returns contract-shaped ``POST /v1/chat`` responses.
"""

from __future__ import annotations

import json

import httpx

from backend.telegram import format as fmt
from backend.telegram.handlers import HttpApiClient
from telegram_support import (
    OTHER_USER,
    RATE_MICRO,
    USER,
    WALLET_A,
    WALLET_B,
    make_harness,
)


def linked_harness(**kwargs):
    harness = make_harness(**kwargs)
    harness.store.link(USER, WALLET_A)
    return harness


def buttons(markup):
    if not markup:
        return []
    return [button for row in markup.get("inline_keyboard", []) for button in row]


def callback_data(markup, label):
    for button in buttons(markup):
        if button.get("text") == label:
            return button["callback_data"]
    raise AssertionError(f"no {label!r} button in {markup}")


def chat_calls(harness):
    return [call for call in harness.api.calls if call[0] == "chat"]


def test_agent_requires_a_linked_wallet():
    harness = make_harness()

    harness.send("/agent what is the rate")

    text = harness.transport.sent_texts()[-1]
    assert "/connect" in text
    assert "No money moved." in text
    assert not chat_calls(harness)


def test_free_text_calls_the_chat_endpoint():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_1",
        "reply": "The desk rate is live.",
        "action": None,
        "model": "fake-model",
    }

    harness.send("what is the rate")

    assert harness.transport.sent_texts()[-1] == "The desk rate is live."
    assert chat_calls(harness)[0][1:] == (WALLET_A, "what is the rate", None)
    assert ("chat", USER, WALLET_A) in harness.api.auth_calls


def test_agent_reuses_the_conversation_id():
    harness = linked_harness()

    harness.send("/agent hello")
    harness.send("/agent and again")

    calls = chat_calls(harness)
    assert calls[0][3] is None
    assert calls[1][3] == "conv_1"


def test_agent_set_rules_is_only_a_proposal_until_confirmed():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_rules",
        "reply": "Here is what I heard.",
        "action": {
            "type": "set_rules",
            "payee_id": None,
            "amount_usdc": None,
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": "10",
            "min_rate_micro": RATE_MICRO - 1_000_000,
            "approval_threshold_usdc": "1",
            "expires_at": None,
        },
        "model": "fake-model",
    }

    harness.send("/agent cap me at 2 per payout and 10 per week")

    text = harness.transport.sent_texts()[-1]
    assert "Proposed limits" in text
    assert fmt.format_usdc(2_000_000) in text
    assert fmt.format_usdc(10_000_000) in text
    assert "Confirm rules" in [b["text"] for b in buttons(harness.transport.sent_markup()[-1])]
    # Nothing is saved from the chat reply alone.
    assert not [c for c in harness.api.calls if c[0] == "create_rule"]

    token = callback_data(harness.transport.sent_markup()[-1], "Confirm rules").split(":")[-1]
    harness.callback(f"agent:rules:{token}")

    saved = [c for c in harness.api.calls if c[0] == "create_rule"]
    assert len(saved) == 1
    assert saved[0][1] == WALLET_A
    assert saved[0][2] == {
        "per_payout_cap_usdc": 2_000_000,
        "weekly_cap_usdc": 10_000_000,
        "min_rate_micro": RATE_MICRO - 1_000_000,
        "approval_threshold_usdc": 1_000_000,
        "payee_allowlist": [],
    }
    assert harness.transport.edited_texts()[-1].startswith("Rules saved.")


def test_agent_set_rules_without_a_cap_does_not_invent_one():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_bad",
        "reply": "I heard a per-payout cap.",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": None,
            "min_rate_micro": 0,
            "approval_threshold_usdc": 0,
            "expires_at": None,
        },
        "model": "fake-model",
    }

    harness.send("/agent cap me at 2 per payout")

    text = harness.transport.sent_texts()[-1]
    assert "incomplete" in text.lower()
    assert "No money moved." in text
    assert not [c for c in harness.api.calls if c[0] == "create_rule"]
    assert not harness.transport.edited_markup()


def test_agent_quote_is_created_only_on_confirm():
    harness = linked_harness()
    harness.api.add_payee("Ada", WALLET_A, payee_id="payee_1")
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_quote",
        "reply": "Ready to quote.",
        "action": {
            "type": "quote",
            "payee_id": "payee_1",
            "amount_usdc": "0.1",
        },
        "model": "fake-model",
    }

    harness.send("/agent pay Ada 0.1")

    text = harness.transport.sent_texts()[-1]
    assert "Ada" in text
    assert fmt.format_usdc(100_000) in text
    assert not [c for c in harness.api.calls if c[0] == "create_quote"]

    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm & quote"
    ).split(":")[-1]
    harness.callback(f"agent:quote:{token}")

    quotes = [c for c in harness.api.calls if c[0] == "create_quote"]
    assert quotes == [("create_quote", WALLET_A, "payee_1", 100_000)]
    # The existing quote/pay buttons are reused after the quote exists.
    markup = harness.transport.edited_markup()[-1]
    data = {b["callback_data"] for b in buttons(markup)}
    assert "pay:q_1" in data
    assert "refresh:q_1" in data
    assert "cancel:q_1" in data


def test_agent_pause_is_confirmed_before_the_rules_api():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_pause",
        "reply": "I can pause payouts.",
        "action": {"type": "pause"},
        "model": "fake-model",
    }

    harness.send("pause my payouts")

    assert not [c for c in harness.api.calls if c[0] == "set_rule_active"]
    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm pause"
    ).split(":")[-1]
    harness.callback(f"agent:pause:{token}")

    assert ("set_rule_active", WALLET_A, True) in harness.api.calls
    assert "Paused." in harness.transport.edited_texts()[-1]


def test_agent_model_unavailable_is_typed_and_does_not_invent_an_action():
    harness = linked_harness()
    harness.api.fail("chat", "MODEL_UNAVAILABLE", "quota exhausted")

    harness.send("/agent pay Ada 0.1")

    text = harness.transport.sent_texts()[-1]
    assert "MODEL_UNAVAILABLE" in text
    assert "No money moved." in text
    assert not [c for c in harness.api.calls if c[0] == "create_quote"]
    assert not harness.transport.sent_markup()[-1]


def test_agent_cancel_does_not_call_the_api():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_cancel",
        "reply": "A proposal.",
        "action": {"type": "resume"},
        "model": "fake-model",
    }

    harness.send("resume payouts")
    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm resume"
    ).split(":")[-1]
    harness.callback(f"agent:cancel:{token}")

    assert not [c for c in harness.api.calls if c[0] == "set_rule_active"]
    assert "Cancelled" in harness.transport.edited_texts()[-1]
    assert "No money moved." in harness.transport.edited_texts()[-1]


def test_agent_unknown_action_is_plain_chat():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_unknown",
        "reply": "I did not understand that as an action.",
        "action": {"type": "frobnicate"},
        "model": "fake-model",
    }

    harness.send("do something odd")

    assert harness.transport.sent_texts()[-1] == (
        "I did not understand that as an action."
    )
    assert not [c for c in harness.api.calls if c[0] in {"create_quote", "create_rule"}]


def test_agent_rules_confirm_failure_is_typed():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_fail",
        "reply": "Proposal.",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": "10",
            "min_rate_micro": 0,
            "approval_threshold_usdc": 0,
            "expires_at": None,
        },
        "model": "fake-model",
    }
    harness.api.fail("create_rule", "OVER_CAP", "over the platform cap")

    harness.send("cap me at 2 and 10")
    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm rules"
    ).split(":")[-1]
    harness.callback(f"agent:rules:{token}")

    text = harness.transport.edited_texts()[-1]
    assert "OVER_CAP" in text
    assert "No money moved." in text


def test_agent_pause_unsupported_endpoint_is_typed():
    harness = linked_harness()
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_unsupported",
        "reply": "Proposal.",
        "action": {"type": "pause"},
        "model": "fake-model",
    }
    harness.api.fail("set_rule_active", "RULES_UNAVAILABLE", "no endpoint")

    harness.send("pause")
    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm pause"
    ).split(":")[-1]
    harness.callback(f"agent:pause:{token}")

    text = harness.transport.edited_texts()[-1]
    assert "RULES_UNAVAILABLE" in text
    assert "No money moved." in text


def test_agent_help_and_welcome_name_the_command():
    harness = make_harness()

    harness.send("/help")
    assert "/agent" in harness.transport.sent_texts()[-1]

    harness.send("/start")
    assert "/agent" in harness.transport.sent_texts()[-1]


def test_http_chat_sends_the_bot_identity_and_payer():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "conversation_id": "conv_1",
                "reply": "hello",
                "action": None,
                "model": None,
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = HttpApiClient("https://nr.test", bot_token="bot-secret", http_client=http)

    client.chat(
        WALLET_A,
        "what is the rate?",
        conversation_id="conv_0",
        telegram_user_id=USER,
    )

    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/chat"
    assert request.headers["x-bot-token"] == "bot-secret"
    assert request.headers["x-telegram-user"] == str(USER)
    assert request.headers["x-payer"] == WALLET_A
    assert json.loads(request.content) == {
        "message": "what is the rate?",
        "conversation_id": "conv_0",
    }


def test_http_rules_and_pause_use_the_rules_api():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "rule_1", "active": True})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = HttpApiClient("https://nr.test", bot_token="bot-secret", http_client=http)
    proposal = {
        "per_payout_cap_usdc": 2_000_000,
        "weekly_cap_usdc": 10_000_000,
        "min_rate_micro": 0,
        "approval_threshold_usdc": 0,
        "payee_allowlist": [],
    }

    client.create_rule(WALLET_A, proposal, telegram_user_id=USER)
    client.set_rule_active(WALLET_A, paused=True, telegram_user_id=USER)
    client.set_rule_active(WALLET_A, paused=False, telegram_user_id=USER)

    assert [request.url.path for request in seen] == [
        "/v1/rules",
        "/v1/rules/pause",
        "/v1/rules/resume",
    ]
    assert json.loads(seen[0].content) == proposal


def test_agent_action_belongs_to_its_chat():
    harness = linked_harness()
    harness.store.link(OTHER_USER, WALLET_B)
    harness.api.chat_response = {
        "ok": True,
        "conversation_id": "conv_other",
        "reply": "Proposal.",
        "action": {"type": "pause"},
        "model": "fake-model",
    }
    harness.send("pause")
    token = callback_data(
        harness.transport.sent_markup()[-1], "Confirm pause"
    ).split(":")[-1]

    harness.app.handle_update(
        {
            "update_id": 99,
            "callback_query": {
                "id": "cb_other",
                "from": {"id": OTHER_USER, "is_bot": False, "first_name": "Other"},
                "chat_instance": "1",
                "data": f"agent:pause:{token}",
                "message": {
                    "message_id": 10,
                    "date": 1_700_000_000,
                    "chat": {"id": OTHER_USER, "type": "private"},
                    "text": "proposal",
                },
            },
        }
    )

    alerts = harness.transport.payloads("answerCallbackQuery")
    assert any("no longer available" in (a.get("text") or "") for a in alerts)
    assert not [c for c in harness.api.calls if c[0] == "set_rule_active"]
