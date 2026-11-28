"""Tests for the closed tool set and its argument validation."""

from __future__ import annotations

import pytest

from backend.agent import journal, policy, tools
from backend.agent.loop import run_once

from agent_fakes import (
    AMOUNT_01,
    FakeDesk,
    FakeLLM,
    NOW,
    PAYEE_ID,
    PAYER,
    fake_rate,
    make_config,
    make_store,
)


def _ctx(store, config, desk=None, **overrides):
    values = dict(
        payer=PAYER,
        store=store,
        desk=desk or FakeDesk(),
        config=config,
        payee_id=PAYEE_ID,
        amount_in_usdc=AMOUNT_01,
        rate_provider=fake_rate(),
        now=NOW,
    )
    values.update(overrides)
    return tools.ToolContext(**values)


def test_closed_set_rejects_an_unknown_tool():
    with pytest.raises(tools.ToolError) as caught:
        tools.validate_arguments("drain_vault", {})
    assert caught.value.code == tools.CODE_TOOL_NOT_ALLOWED


def test_arguments_reject_an_arbitrary_destination():
    with pytest.raises(tools.ToolError) as caught:
        tools.validate_arguments(
            tools.TOOL_PAY_VAULT,
            {
                "payee_id": PAYEE_ID,
                "amount_usdc": "0.1",
                "destination": "9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3",
            },
        )
    assert caught.value.code == tools.CODE_TOOL_INVALID_ARGUMENT
    assert "destination" in caught.value.detail["unexpected"]


def test_amount_parsing_is_exact_and_never_float():
    assert tools.parse_amount_usdc("0.1") == 100_000
    assert tools.parse_amount_usdc("1") == 1_000_000
    assert tools.parse_amount_usdc("0.000001") == 1
    for bad in ("0", "-0.1", "0.0000001", "abc", "", True, 1.5):
        with pytest.raises(tools.ToolError) as caught:
            tools.parse_amount_usdc(bad)
        assert caught.value.code == tools.CODE_AMOUNT_INVALID


def test_get_rate_falls_back_to_the_desk_state(tmp_path):
    store, config = make_store(tmp_path / "agent-rate.db")
    ctx = _ctx(store, config, rate_provider=None)
    result = tools.execute(ctx, tools.TOOL_GET_RATE, {})
    assert result.ok is True
    assert result.data["rate_micro"] == 1_400_000_000


def test_get_rule_and_list_payees_are_read_only(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    ctx = _ctx(store, config)

    rule = tools.execute(ctx, tools.TOOL_GET_RULE, {})
    assert rule.ok is True
    assert rule.data["per_payout_cap_usdc"] == 1_000_000

    payees = tools.execute(ctx, tools.TOOL_LIST_PAYEES, {})
    assert payees.ok is True
    assert [item["id"] for item in payees.data["payees"]] == [PAYEE_ID]


def test_quote_returns_rate_out_min_and_expiry(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    ctx = _ctx(store, config)

    result = tools.execute(
        ctx,
        tools.TOOL_QUOTE,
        {"payee_id": PAYEE_ID, "amount_usdc": "0.1"},
    )

    assert result.ok is True
    assert result.action == "quoted"
    assert result.data["rate_micro"] == 1_400_000_000
    assert result.data["amount_out_cngn"] > 0
    assert result.data["min_out_cngn"] > 0
    assert result.data["expires_at_epoch"] == NOW + 45
    assert result.data["approval_required"] is False


def test_hold_tool_requires_a_reason(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    ctx = _ctx(store, config)
    with pytest.raises(tools.ToolError) as caught:
        tools.execute(ctx, tools.TOOL_HOLD, {})
    assert caught.value.code == tools.CODE_TOOL_MISSING_ARGUMENT


def test_receipt_lookup_after_a_paid_run(tmp_path):
    store, config = make_store(tmp_path / "agent.db")
    desk = FakeDesk()
    result = run_once(
        payer=PAYER,
        payee_id=PAYEE_ID,
        amount_in_usdc=AMOUNT_01,
        store=store,
        desk=desk,
        llm=FakeLLM(
            tools.TOOL_PAY_VAULT,
            {"reason": "within the payer's rule"},
        ),
        config=config,
        rate_provider=fake_rate(),
        journal_path=str(tmp_path / "journal.jsonl"),
        now=NOW,
    )
    assert result.action == "paid"
    payout = store.payouts.list(PAYER)[0]

    ctx = _ctx(store, config)
    found = tools.execute(ctx, tools.TOOL_RECEIPT, {"payout_id": payout.id})
    assert found.ok is True
    assert found.data["txid"] == result.txid
    assert found.data["receipt_id"] == payout.receipt_id

    with pytest.raises(tools.ToolError) as caught:
        tools.execute(ctx, tools.TOOL_RECEIPT, {"payout_id": "po_missing"})
    assert caught.value.code == tools.CODE_RECEIPT_NOT_FOUND


def test_journal_is_append_only_jsonl(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal.append({"run_id": "1", "action": "held"}, path=path)
    journal.append({"run_id": "2", "action": "paid"}, path=path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert [entry["run_id"] for entry in journal.read(path)] == ["1", "2"]
    # The runtime directory also carries its own ignore file.
    assert (tmp_path / ".gitignore").exists()
