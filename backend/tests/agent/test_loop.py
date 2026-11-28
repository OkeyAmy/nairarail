"""End-to-end agent decisions with a fake model and fake vault desk."""

from __future__ import annotations

import json
from typing import Any

import httpx

from backend.agent import journal, policy, tools
from backend.agent.llm import LLMClient, LLMError, ModelConfig
from backend.agent.loop import pick_due_schedule, run_once
from backend.core.models import PayoutStatus
from backend.worker.models import Schedule, iso
from backend.worker.state import WorkerState
from datetime import datetime, timezone

from agent_fakes import (
    AMOUNT_01,
    DESK,
    FakeDesk,
    FakeLLM,
    LOW_RATE_MICRO,
    MIN_RATE_MICRO,
    NOW,
    OTHER_PAYEE_ID,
    PAYEE_ID,
    PAYEE_WALLET,
    PAYER,
    SOURCE_RATE_MICRO,
    TXID,
    desk_error,
    fake_rate,
    make_store,
)


def _run(
    tmp_path,
    *,
    store,
    config,
    desk=None,
    llm=None,
    payee_id=PAYEE_ID,
    amount=AMOUNT_01,
    due=False,
    worker_state=None,
    rate_micro=SOURCE_RATE_MICRO,
):
    journal_path = tmp_path / "journal.jsonl"
    return run_once(
        payer=PAYER,
        payee_id=payee_id,
        amount_in_usdc=amount,
        due=due,
        store=store,
        desk=desk or FakeDesk(),
        llm=llm,
        config=config,
        rate_provider=fake_rate(rate_micro),
        journal_path=str(journal_path),
        worker_state=worker_state,
        now=NOW,
    )


def _entries(tmp_path):
    return journal.read(tmp_path / "journal.jsonl")


def test_pay_vault_within_rules_executes_vault_fill(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "paid"
    assert result.ok is True
    assert result.reason == "OK"
    assert result.txid == TXID
    assert desk.build_calls and desk.build_calls[0]["mode"] == "vault"
    assert desk.build_calls[0]["recipient"] == PAYEE_WALLET
    assert desk.build_calls[0]["payer"] == PAYER
    assert desk.submit_calls == [
        {"tx": "ZmFrZS12YXVsdC10eA==", "sign_payer": False, "mode": "vault"}
    ]

    payouts = store.payouts.list(PAYER)
    assert len(payouts) == 1
    assert payouts[0].status == PayoutStatus.SETTLED
    assert payouts[0].txid == TXID
    assert payouts[0].amount_in_usdc == AMOUNT_01
    assert store.receipts.get_by_payout(payouts[0].id) is not None

    entries = _entries(tmp_path)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["action"] == "paid"
    assert entry["tool"] == tools.TOOL_PAY_VAULT
    assert entry["txid"] == TXID
    assert entry["model"] == "fake-model"
    assert entry["mode"] == "vault"
    assert entry["quote"]["amount_in_usdc"] == AMOUNT_01


def test_decision_request_sends_only_two_reason_tools_and_full_facts(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    llm = FakeLLM(tools.TOOL_HOLD, {"reason": "no payout"})

    result = _run(tmp_path, store=store, config=config, llm=llm)

    assert result.action == "held"
    call = llm.calls[0]
    specs = call["tools"]
    assert [spec["function"]["name"] for spec in specs] == ["pay_vault", "hold"]
    expected_parameters = {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    }
    for spec in specs:
        assert spec["function"]["parameters"] == expected_parameters

    prompt = call["messages"][1]["content"]
    assert PAYER in prompt
    assert PAYEE_ID in prompt
    assert "0.1" in prompt
    assert f"{SOURCE_RATE_MICRO / 1e6:.6f}" in prompt
    assert "per payout 1.000000" in prompt
    assert "weekly 5.000000" in prompt
    assert f"Minimum rate: {MIN_RATE_MICRO / 1e6:.6f}" in prompt
    assert "Allowed actions: pay_vault, hold" in prompt
    assert "exactly one" in call["messages"][0]["content"]


def test_decision_http_payload_has_exactly_two_tools(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "pay_vault",
                                        "arguments": '{"reason":"within rules"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    model_config = ModelConfig(
        base_url="https://fake.example/v1",
        api_key="fake-key",
        model="fake-model",
    )
    client = LLMClient(
        model_config,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = _run(tmp_path, store=store, config=config, llm=client)

    assert result.action == "paid"
    names = [tool["function"]["name"] for tool in seen["body"]["tools"]]
    assert names == ["pay_vault", "hold"]
    expected_parameters = {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    }
    for tool in seen["body"]["tools"]:
        assert tool["function"]["parameters"] == expected_parameters


def test_malformed_or_missing_tool_call_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    for code in ("MALFORMED_FUNCTION_CALL", "MODEL_NO_TOOL_CALL"):
        desk = FakeDesk()
        llm = FakeLLM(error=LLMError(code, "no usable call"))
        result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

        assert result.action == "held"
        assert result.reason == code
        assert desk.quote_calls == []
        assert desk.build_calls == []


def test_model_quota_holds_without_payment(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(error=LLMError("MODEL_QUOTA", "daily quota exhausted"))

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == "MODEL_QUOTA"
    assert desk.quote_calls == []
    assert desk.build_calls == []
    assert desk.submit_calls == []
    assert _entries(tmp_path)[-1]["reason"] == "MODEL_QUOTA"


def test_invalid_decision_arguments_hold(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(tools.TOOL_PAY_VAULT, {})

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == tools.CODE_TOOL_MISSING_ARGUMENT
    assert desk.build_calls == []


def test_over_cap_holds_and_never_builds(tmp_path):
    store, config = make_store(tmp_path / "agent.db", per_payout_cap=1_000_000)
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "attempted over-cap payout"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm, amount=6_000_000)

    assert result.action == "held"
    assert result.reason == policy.REASON_OVER_CAP
    assert result.data["policy"]["detail"]["cap_type"] == "per_payout"
    assert desk.build_calls == []
    assert desk.submit_calls == []
    assert store.payouts.list(PAYER) == []
    assert _entries(tmp_path)[-1]["reason"] == policy.REASON_OVER_CAP


def test_platform_ceiling_wins_over_larger_rule(tmp_path):
    store, config = make_store(tmp_path / "agent.db", per_payout_cap=10_000_000)
    # The platform ceiling is 5 USDC in make_config.
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "attempted over-cap payout"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm, amount=6_000_000)

    assert result.action == "held"
    assert result.reason == policy.REASON_OVER_CAP
    assert result.data["policy"]["detail"]["cap_usdc"] == config.max_payout_usdc
    assert desk.build_calls == []


def test_weekly_cap_holds(tmp_path):
    store, config = make_store(
        tmp_path / "agent.db",
        per_payout_cap=1_000_000,
        weekly_cap=50_000,
    )
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == policy.REASON_OVER_CAP
    assert result.data["policy"]["detail"]["cap_type"] == "weekly"
    assert desk.build_calls == []


def test_unknown_payee_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "attempted payout"},
    )

    result = _run(
        tmp_path,
        store=store,
        config=config,
        desk=desk,
        llm=llm,
        payee_id="payee_missing",
    )

    assert result.action == "held"
    assert result.reason == policy.REASON_PAYEE_MISSING
    assert desk.build_calls == []
    assert desk.submit_calls == []


def test_payee_off_the_signed_allowlist_holds(tmp_path):
    store, config = make_store(
        tmp_path / "agent.db",
        rule_allowlist=[OTHER_PAYEE_ID],
        create_other_payee=True,
    )
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == policy.REASON_PAYEE_NOT_ALLOWED
    assert desk.build_calls == []


def test_payee_not_allowlisted_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db", payee_allowlisted=False)
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == policy.REASON_PAYEE_NOT_ALLOWED
    assert desk.build_calls == []


def test_low_rate_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db", min_rate_micro=MIN_RATE_MICRO)
    desk = FakeDesk(rate_micro=LOW_RATE_MICRO)
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == policy.REASON_RATE_TOO_LOW
    assert desk.build_calls == []


def test_approval_threshold_holds(tmp_path):
    store, config = make_store(
        tmp_path / "agent.db",
        approval_threshold=50_000,
    )
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == policy.REASON_APPROVAL_REQUIRED
    assert desk.build_calls == []
    assert desk.submit_calls == []


def test_invalid_tool_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM("transfer_everything", {"amount_usdc": "999"})

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == tools.CODE_TOOL_NOT_ALLOWED
    assert desk.quote_calls == []
    assert desk.build_calls == []
    entry = _entries(tmp_path)[-1]
    assert entry["tool"] == "transfer_everything"
    assert entry["reason"] == tools.CODE_TOOL_NOT_ALLOWED


def test_no_model_key_holds_without_calling_the_desk(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = LLMClient(ModelConfig(base_url="", api_key="", model=""))

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == "MODEL_NOT_CONFIGURED"
    assert desk.quote_calls == []
    assert store.payouts.list(PAYER) == []
    assert _entries(tmp_path)[-1]["reason"] == "MODEL_NOT_CONFIGURED"


def test_llm_error_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(error=LLMError("MODEL_ERROR", "upstream down"))

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == "MODEL_ERROR"
    assert desk.quote_calls == []


def test_unknown_outcome_is_never_retried(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    desk.submit_error = desk_error("UNKNOWN_OUTCOME", txid=TXID)
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    first = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert first.action == "unknown"
    assert first.reason == "UNKNOWN_OUTCOME"
    assert first.txid == TXID
    assert len(desk.submit_calls) == 1
    assert len(desk.build_calls) == 1
    payouts = store.payouts.list(PAYER)
    assert len(payouts) == 1
    assert payouts[0].status == PayoutStatus.UNKNOWN
    assert payouts[0].txid == TXID
    assert _entries(tmp_path)[-1]["action"] == "unknown"

    # A second run for the same payee and amount is blocked before any quote,
    # build or submit. The unknown outcome stays exactly where it was.
    second = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert second.action == "held"
    assert second.reason == policy.REASON_UNKNOWN_PENDING
    assert len(desk.submit_calls) == 1
    assert len(store.payouts.list(PAYER, status="unknown")) == 1
    assert len(store.payouts.list(PAYER)) == 1


def test_hold_tool_records_reason_without_money(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(tools.TOOL_HOLD, {"reason": "rate too low"})

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == "RATE_TOO_LOW"
    assert result.tool == tools.TOOL_HOLD
    assert desk.build_calls == []
    assert desk.submit_calls == []
    entry = _entries(tmp_path)[-1]
    assert entry["tool"] == "hold"
    assert entry["reason"] == "RATE_TOO_LOW"


def test_one_payout_action_per_run_is_enforced_by_the_tool(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    ctx = tools.ToolContext(
        payer=PAYER,
        store=store,
        desk=desk,
        config=config,
        payee_id=PAYEE_ID,
        amount_in_usdc=AMOUNT_01,
        rate_provider=fake_rate(),
        now=NOW,
        paid_this_run=True,
    )

    try:
        tools.execute_decision(
            ctx,
            tools.TOOL_PAY_VAULT,
            {"reason": "second payout"},
        )
    except tools.ToolError as exc:
        assert exc.code == policy.REASON_ONE_ACTION
    else:  # pragma: no cover - the tool must refuse
        raise AssertionError("a second payout was allowed")
    assert desk.build_calls == []
    assert desk.submit_calls == []


def test_no_arbitrary_destination_argument_is_accepted(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {
            "reason": "within the payer's rule",
            "recipient": "9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3",
        },
    )

    result = _run(tmp_path, store=store, config=config, desk=desk, llm=llm)

    assert result.action == "held"
    assert result.reason == tools.CODE_TOOL_INVALID_ARGUMENT
    assert desk.build_calls == []
    assert desk.submit_calls == []


def test_due_mode_processes_at_most_one_schedule(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    state = WorkerState(tmp_path / "worker-state.json").load()
    first = Schedule(
        id="sched_first",
        payer=PAYER,
        payee_id=PAYEE_ID,
        amount_in_usdc=AMOUNT_01,
        cadence="once",
        due_at=iso(datetime.fromtimestamp(NOW - 100, tz=timezone.utc)),
        active=True,
    )
    second = Schedule(
        id="sched_second",
        payer=PAYER,
        payee_id=PAYEE_ID,
        amount_in_usdc=AMOUNT_01,
        cadence="once",
        due_at=iso(datetime.fromtimestamp(NOW - 50, tz=timezone.utc)),
        active=True,
    )
    state.upsert_schedule(first)
    state.upsert_schedule(second)
    state.save()
    desk = FakeDesk()
    llm = FakeLLM(
        tools.TOOL_PAY_VAULT,
        {"reason": "within the payer's rule"},
    )

    result = _run(
        tmp_path,
        store=store,
        config=config,
        desk=desk,
        llm=llm,
        due=True,
        worker_state=state,
        payee_id=None,
        amount=None,
    )

    assert result.action == "paid"
    assert result.schedule_id == "sched_first"
    assert len(desk.submit_calls) == 1
    assert len(_entries(tmp_path)) == 1
    state = WorkerState(tmp_path / "worker-state.json").load()
    assert state.get_schedule("sched_first").last_outcome == "settled"
    assert state.get_schedule("sched_second").last_outcome is None
    assert pick_due_schedule(state, now=NOW + 1).id == "sched_second"


def test_due_mode_with_nothing_due_holds(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    state = WorkerState(tmp_path / "worker-state.json").load()

    result = _run(
        tmp_path,
        store=store,
        config=config,
        desk=FakeDesk(),
        llm=FakeLLM(tools.TOOL_HOLD, {"reason": "should not be called"}),
        due=True,
        worker_state=state,
        payee_id=None,
        amount=None,
    )

    assert result.action == "held"
    assert result.reason == "NO_DUE_SCHEDULE"
    assert _entries(tmp_path)[-1]["reason"] == "NO_DUE_SCHEDULE"
