"""ChatService: deterministic commands, action cards, safety refusals."""

from __future__ import annotations

import pytest

from backend.agent.llm import CODE_MODEL_NOT_CONFIGURED, LLMError
from backend.chat.prompts import HISTORY_LIMIT
from backend.chat.service import MODEL_UNAVAILABLE, ChatService
from backend.chat.store import new_conversation_id
from backend.core.models import Payout, PayoutStatus, new_id

from chat_support import (
    OTHER_PAYEE_WALLET,
    OTHER_PAYER,
    PAYEE_WALLET,
    PAYER,
    FakeLLM,
)


def fake_service(store, chat_store, config, desk, payload=None, error=None):
    llm = FakeLLM(payload=payload, error=error)
    return (
        ChatService(store, config, chat_store=chat_store, desk=desk, llm=llm),
        llm,
    )


# --------------------------------------------------------------- deterministic
def test_rate_command_answers_from_the_desk_without_a_model(service, desk):
    result = service.handle(PAYER, "rate")
    assert result.ok is True
    assert result.action is None
    assert result.model is None
    assert "1,400" in result.reply
    assert "1,372" in result.reply  # 200 bps spread
    assert desk.quote_calls == 0
    assert service._llm.calls == []  # type: ignore[attr-defined]


def test_rate_command_does_not_invent_a_rate_when_the_desk_fails(
    store, chat_store, config, desk
):
    def broken_state():
        raise RuntimeError("desk down")

    desk.state = broken_state  # type: ignore[assignment]
    service, llm = fake_service(store, chat_store, config, desk)
    result = service.handle(PAYER, "/rate")
    assert result.ok is True
    assert "unavailable" in result.reply
    assert llm.calls == []


def test_rules_command_reads_the_signed_rule(service, rule):
    result = service.handle(PAYER, "rules")
    assert "Per payout 5 USDC" in result.reply
    assert "per week 20 USDC" in result.reply
    assert rule.id in result.reply
    assert service._llm.calls == []  # type: ignore[attr-defined]


def test_rules_command_without_a_rule_is_honest(service):
    result = service.handle(PAYER, "rules?")
    assert "No payout rules" in result.reply
    assert "5" not in result.reply and "20" not in result.reply


def test_payees_command_lists_saved_payees(service, ada):
    result = service.handle(PAYER, "payees")
    assert "Ada" in result.reply
    assert ada.id in result.reply
    assert "allowlisted" in result.reply
    assert PAYEE_WALLET not in result.reply  # truncated


def test_receipts_command_lists_recent_payouts(service, store, ada):
    store.payouts.create(
        Payout(
            id=new_id("po"),
            quote_id="qt_test",
            payer=PAYER,
            payee_id=ada.id,
            amount_in_usdc=100_000,
            amount_out_cngn=140_000_000,
            status=PayoutStatus.QUOTED,
        )
    )
    result = service.handle(PAYER, "receipts")
    assert "Ada" in result.reply
    assert "0.1 USDC" in result.reply
    assert "quoted" in result.reply


def test_receipts_command_with_no_payouts(service):
    result = service.handle(PAYER, "receipts")
    assert "No payouts yet" in result.reply


def test_help_command(service):
    result = service.handle(PAYER, "help")
    assert "never move money" in result.reply
    assert "pay Ada 0.1" in result.reply


# ---------------------------------------------------------------- quote / pay
def test_quote_action_card_for_pay_ada_does_not_move_money(
    store, chat_store, config, desk, ada, rule
):
    payload = {
        "reply": "Ada is saved.",
        "action": {"type": "quote", "payee_id": ada.id, "amount_usdc": "0.1"},
    }
    service, llm = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ada 0.1")

    assert result.ok is True
    assert result.model == "fake-gemini"
    assert result.action == {
        "type": "quote",
        "payee_id": ada.id,
        "amount_usdc": "0.1",
        "expires_at": None,
    }
    assert "nothing has moved" in result.reply.lower()
    assert store.quotes.list(PAYER) == []
    assert store.payouts.count() == 0
    assert desk.quote_calls == 0
    assert desk.build_calls == 0
    assert desk.submit_calls == 0
    assert len(llm.calls) == 1


def test_pay_action_card_resolves_a_name_used_as_payee_id(
    store, chat_store, config, desk, ada, rule
):
    payload = {
        "reply": "ok",
        "action": {"type": "pay", "payee_id": "ada", "amount_usdc": 0.1},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ada 0.1")
    assert result.action is not None
    assert result.action["type"] == "pay"
    assert result.action["payee_id"] == ada.id
    assert result.action["amount_usdc"] == "0.1"
    assert store.payouts.count() == 0


def test_unknown_payee_yields_no_action(
    store, chat_store, config, desk, rule
):
    payload = {
        "reply": "ok",
        "action": {"type": "pay", "payee_id": "payee_ghost", "amount_usdc": "1"},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ghost 1")
    assert result.ok is True
    assert result.action is None
    assert "couldn't find" in result.reply
    assert store.payouts.count() == 0


def test_non_allowlisted_payee_yields_no_action(
    store, chat_store, config, desk
):
    payee = store.payees.create(
        payer=PAYER, name="Bob", wallet=OTHER_PAYEE_WALLET, allowlisted=False
    )
    payload = {
        "reply": "ok",
        "action": {"type": "quote", "payee_id": payee.id, "amount_usdc": "1"},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Bob 1")
    assert result.action is None
    assert "not allowlisted" in result.reply


@pytest.mark.parametrize("amount", ["abc", "0", "-1", "0.0000001"])
def test_bad_amount_yields_no_action(store, chat_store, config, desk, ada, amount):
    payload = {
        "reply": "ok",
        "action": {"type": "pay", "payee_id": ada.id, "amount_usdc": amount},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, f"pay Ada {amount}")
    assert result.ok is True
    assert result.action is None
    assert "amount" in result.reply.lower()
    assert store.payouts.count() == 0


def test_over_cap_yields_no_action(store, chat_store, config, desk, ada, rule):
    payload = {
        "reply": "ok",
        "action": {"type": "quote", "payee_id": ada.id, "amount_usdc": "6"},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ada 6")
    assert result.action is None
    assert "per-payout cap" in result.reply
    assert "5 USDC" in result.reply


# ------------------------------------------------------------------- set_rules
def test_set_rules_proposal_uses_only_stated_caps_and_creates_nothing(
    store, chat_store, config, desk
):
    payload = {
        "reply": "ok",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": "10",
        },
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "cap 2 per payout, 10 per week")

    assert result.ok is True
    assert result.action == {
        "type": "set_rules",
        "per_payout_cap_usdc": "2",
        "weekly_cap_usdc": "10",
        "expires_at": None,
    }
    assert "no rule has been created" in result.reply.lower()
    assert store.rules.latest(PAYER) is None


def test_set_rules_missing_weekly_cap_asks_no_default(
    store, chat_store, config, desk
):
    payload = {
        "reply": "ok",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
        },
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "cap 2 per payout")
    assert result.action is None
    assert "weekly cap" in result.reply
    assert "10" not in result.reply and "20" not in result.reply
    assert store.rules.latest(PAYER) is None


def test_set_rules_missing_both_caps_asks(store, chat_store, config, desk):
    payload = {"reply": "ok", "action": {"type": "set_rules"}}
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "set my limits")
    assert result.action is None
    assert "I won't guess" in result.reply
    assert store.rules.latest(PAYER) is None


def test_set_rules_rejects_numbers_the_user_did_not_state(
    store, chat_store, config, desk
):
    payload = {
        "reply": "ok",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": "10",
        },
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "set my limits")
    assert result.action is None
    assert "isn't a number you stated" in result.reply
    assert store.rules.latest(PAYER) is None


def test_set_rules_accepts_a_stated_minimum_rate(
    store, chat_store, config, desk
):
    payload = {
        "reply": "ok",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "2",
            "weekly_cap_usdc": "10",
            "min_rate_micro": 1_390_000_000,
            "approval_threshold_usdc": "5",
        },
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(
        PAYER,
        "cap 2 per payout, 10 per week, minimum rate 1390, ask me above 5",
    )
    assert result.action is not None
    assert result.action["min_rate_micro"] == 1_390_000_000
    assert result.action["approval_threshold_usdc"] == "5"
    assert store.rules.latest(PAYER) is None


def test_set_rules_per_payout_above_weekly_is_refused(
    store, chat_store, config, desk
):
    payload = {
        "reply": "ok",
        "action": {
            "type": "set_rules",
            "per_payout_cap_usdc": "10",
            "weekly_cap_usdc": "2",
        },
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "cap 10 per payout, 2 per week")
    assert result.action is None
    assert "can't be above" in result.reply
    assert store.rules.latest(PAYER) is None


# --------------------------------------------------------------- pause / resume
@pytest.mark.parametrize("kind", ["pause", "resume"])
def test_pause_resume_are_confirmation_cards_only(
    store, chat_store, config, desk, rule, kind
):
    payload = {"reply": "ok", "action": {"type": kind}}
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, kind)
    assert result.ok is True
    assert result.action == {"type": kind, "expires_at": None}
    assert "nothing has changed" in result.reply.lower()
    assert store.rules.latest(PAYER).id == rule.id


# -------------------------------------------------------------- model failures
def test_model_unavailable_returns_typed_error_and_no_action(
    store, chat_store, config, desk
):
    error = LLMError(CODE_MODEL_NOT_CONFIGURED, "model is not configured")
    service, llm = fake_service(
        store, chat_store, config, desk, error=error
    )
    result = service.handle(PAYER, "pay Ada 0.1")

    assert result.ok is False
    assert result.code == MODEL_UNAVAILABLE
    assert result.action is None
    assert result.model is None
    assert "unavailable" in result.reply
    assert store.payouts.count() == 0
    assert store.quotes.list(PAYER) == []
    assert len(llm.calls) == 1


def test_unexpected_transport_exception_is_model_unavailable(
    store, chat_store, config, desk
):
    service, _ = fake_service(
        store, chat_store, config, desk, error=RuntimeError("boom")
    )
    result = service.handle(PAYER, "pay Ada 0.1")
    assert result.ok is False
    assert result.code == MODEL_UNAVAILABLE
    assert result.action is None
    assert "boom" not in result.reply


@pytest.mark.parametrize(
    "payload",
    [
        {"reply": "ok", "action": {"type": "transfer_money"}},
        {"reply": "ok", "action": {"type": "pay", "payee_id": "x", "amount_usdc": "1", "wallet": "attacker"}},
        {"reply": "ok", "action": {"type": "pause", "force": True}},
        {"reply": "ok", "action": {"type": "set_rules", "weekly_cap_usdc": "10", "per_payout_cap_usdc": "2", "extra": 1}},
        {"reply": "ok", "action": {"type": "pay"}, "reasoning": "hidden"},
        {"reply": "", "action": None},
    ],
)
def test_model_schema_violations_fail_closed(
    store, chat_store, config, desk, payload
):
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "do something")
    assert result.ok is False
    assert result.code == MODEL_UNAVAILABLE
    assert result.action is None
    assert store.payouts.count() == 0


def test_history_is_included_in_the_prompt(service, store, chat_store, ada):
    cid = new_conversation_id()
    for index in range(HISTORY_LIMIT + 2):
        chat_store.append(cid, PAYER, "user", f"earlier {index}")

    service.handle(PAYER, "pay Ada 0.1", cid)
    messages = service._llm.calls[0]  # type: ignore[attr-defined]
    contents = [item["content"] for item in messages]
    assert contents[0].startswith("You are NairaRail's assistant")
    # Last 8 history messages, then the current turn.
    assert sum(1 for text in contents if text.startswith("earlier ")) == HISTORY_LIMIT
    assert "earlier 0" not in contents[2] and "earlier 1" not in contents
    assert contents[-1] == "pay Ada 0.1"
    assert contents[-2] == f"earlier {HISTORY_LIMIT + 1}"


def test_prompt_includes_facts_but_never_the_key(service, store, ada, rule):
    service.handle(PAYER, "pay Ada 0.1")
    messages = service._llm.calls[0]  # type: ignore[attr-defined]
    facts = messages[1]["content"]
    assert PAYER in facts
    assert "Ada" in facts
    assert "per payout 5 USDC" in facts
    assert "1,400" in facts
    for item in messages:
        assert "MODEL_API_KEY" not in item["content"]
        assert "Bearer " not in item["content"]


def test_conversation_history_is_persisted_for_each_turn(
    store, chat_store, config, desk, ada, rule
):
    payload = {
        "reply": "ok",
        "action": {"type": "quote", "payee_id": ada.id, "amount_usdc": "0.1"},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ada 0.1")
    stored = service.history(PAYER, result.conversation_id)
    assert [item["role"] for item in stored] == ["user", "assistant"]
    assert stored[1]["action"]["payee_id"] == ada.id


def test_conversations_are_not_readable_by_another_payer(service, store, ada):
    result = service.handle(PAYER, "rate")
    assert service.history(OTHER_PAYER, result.conversation_id) == []


def test_another_payers_conversation_id_is_not_reused(service, store, ada, rule):
    first = service.handle(PAYER, "rate")
    from backend.chat.service import ChatError

    with pytest.raises(ChatError) as error:
        service.handle(OTHER_PAYER, "pay Ada 0.1", first.conversation_id)
    assert error.value.code == "NOT_FOUND"
    assert error.value.status == 404


def test_natural_phrasing_of_a_command_skips_the_model(
    store, chat_store, config, desk
):
    error = LLMError(CODE_MODEL_NOT_CONFIGURED, "model is not configured")
    service, llm = fake_service(store, chat_store, config, desk, error=error)
    result = service.handle(PAYER, "what's the current rate?")
    assert result.ok is True
    assert "1,400" in result.reply
    assert llm.calls == []


def test_payee_must_be_on_the_signed_allowlist(
    store, chat_store, config, desk
):
    allowed = store.payees.create(
        payer=PAYER, name="Ada", wallet=PAYEE_WALLET, allowlisted=True
    )
    other = store.payees.create(
        payer=PAYER, name="Bob", wallet=OTHER_PAYEE_WALLET, allowlisted=True
    )
    store.rules.create(
        payer=PAYER,
        per_payout_cap_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
        payee_allowlist=[other.id],
    )
    payload = {
        "reply": "ok",
        "action": {"type": "pay", "payee_id": allowed.id, "amount_usdc": "0.1"},
    }
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "pay Ada 0.1")
    assert result.action is None
    assert "signed allowlist" in result.reply


def test_model_cannot_claim_it_moved_money(store, chat_store, config, desk):
    payload = {"reply": "Done! I've sent 0.1 USDC to Ada.", "action": None}
    service, _ = fake_service(store, chat_store, config, desk, payload)
    result = service.handle(PAYER, "did you pay Ada?")
    assert result.ok is True
    assert result.action is None
    assert "nothing has moved" in result.reply.lower()
    assert "i've sent" not in result.reply.lower()


@pytest.mark.parametrize(
    "text", ["hello", "hi", "What can you do", "who are you", "how does this work"]
)
def test_greetings_and_capability_questions_never_call_the_model(service, text):
    result = service.handle(PAYER, text)

    assert result.ok is True
    assert result.action is None
    assert result.model is None
    assert "I can answer rate" in result.reply
    assert service._llm.calls == []  # type: ignore[attr-defined]
