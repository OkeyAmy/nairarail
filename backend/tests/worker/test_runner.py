"""Runner behaviour: due rules, holds, deferral, and the no-retry contract."""

from __future__ import annotations

from datetime import timedelta

import pytest

from backend.worker.models import Schedule, iso, parse_dt
from backend.worker.ports import BackendError
from backend.worker.runner import Runner, RunnerSettings
from backend.worker.state import WorkerState

from support import NOW, FakeBackend, RecordingNotifier, payout, rule

AMOUNT = 100_000  # 0.1 USDC


def make_schedule(**overrides) -> Schedule:
    defaults = dict(
        id="sch_1",
        payer="payer",
        payee_id="payee_1",
        amount_in_usdc=AMOUNT,
        cadence="weekly",
        due_at=iso(NOW - timedelta(hours=1)),
        active=True,
        auto_submit=False,
    )
    defaults.update(overrides)
    return Schedule(**defaults)


def make_runner(tmp_path, backend, schedule, *, settings=None, notifier=None):
    state = WorkerState(tmp_path / "state.json").load()
    state.upsert_schedule(schedule)
    state.save()
    notifier = notifier or RecordingNotifier()
    runner = Runner(
        backend,
        state,
        notifier,
        settings=settings or RunnerSettings(),
        clock=lambda: NOW,
    )
    return state, notifier, runner


# --------------------------------------------------------------------- happy path
def test_due_rule_quotes_then_builds(tmp_path):
    backend = FakeBackend(rules=[rule()], payout_status="built")
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())

    summary = runner.run_once()

    assert summary.due == 1
    assert [o.action for o in summary.outcomes] == ["built"]
    assert len(backend.created_quotes) == 1
    assert len(backend.created_payouts) == 1
    assert backend.created_payouts[0]["auto_submit"] is False
    assert notifier.types() == ["payout.built"]
    assert state.holds == []

    advanced = state.get_schedule("sch_1")
    assert parse_dt(advanced.due_at) == parse_dt(
        iso(NOW - timedelta(hours=1) + timedelta(days=7))
    )


def test_second_pass_is_idempotent(tmp_path):
    backend = FakeBackend(rules=[rule()])
    state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    first = runner.run_once()
    second = runner.run_once()

    assert [o.action for o in first.outcomes] == ["built"]
    assert second.due == 0
    assert second.outcomes == []
    assert len(backend.created_payouts) == 1


def test_settled_auto_submit(tmp_path):
    backend = FakeBackend(rules=[rule()], payout_status="settled")
    state, notifier, runner = make_runner(
        tmp_path,
        backend,
        make_schedule(auto_submit=True),
        settings=RunnerSettings(auto_submit=True),
    )

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["submitted"]
    assert backend.created_payouts[0]["auto_submit"] is True
    assert backend.created_payouts[0]["payer"] == "payer"
    assert "payout.submitted" in notifier.types()
    assert state.get_schedule("sch_1").last_payout_id == "pay_1"


def test_approval_threshold_builds_instead_of_submitting(tmp_path):
    backend = FakeBackend(rules=[rule(approval_threshold=50_000)])
    _state, notifier, runner = make_runner(
        tmp_path,
        backend,
        make_schedule(auto_submit=True),
        settings=RunnerSettings(auto_submit=True),
    )

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["built"]
    assert backend.created_payouts[0]["auto_submit"] is False
    assert notifier.types() == ["payout.approval_required"]
    assert notifier.events[0]["reason"] == "APPROVAL_THRESHOLD"


def test_auto_submit_disabled_by_settings(tmp_path):
    backend = FakeBackend(rules=[rule()])
    _state, notifier, runner = make_runner(
        tmp_path,
        backend,
        make_schedule(auto_submit=True),
        settings=RunnerSettings(auto_submit=False),
    )

    runner.run_once()

    assert backend.created_payouts[0]["auto_submit"] is False
    assert notifier.types() == ["payout.approval_required"]


# -------------------------------------------------------------------------- holds
def test_holds_when_rate_is_below_the_payers_minimum(tmp_path):
    backend = FakeBackend(rules=[rule(min_rate=1_450_000_000)], rate_micro=1_400_000_000)
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["held"]
    assert summary.outcomes[0].reason == "RATE_TOO_LOW"
    assert backend.created_payouts == []
    assert len(state.holds) == 1
    assert state.holds[0]["reason"] == "RATE_TOO_LOW"
    assert notifier.types() == ["payout.held"]
    assert notifier.events[0]["severity"] == "warning"
    assert state.get_schedule("sch_1").last_outcome == "held"


def test_holds_when_quote_output_is_below_min_out(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.amount_out_override = 10
    backend.min_out_override = 140_000_000
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "held"
    assert outcome.reason == "RATE_TOO_LOW"
    assert backend.created_payouts == []


def test_holds_over_per_payout_cap_before_quoting(tmp_path):
    backend = FakeBackend(rules=[rule(per_payout_cap=50_000)])
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "held"
    assert outcome.reason == "OVER_CAP"
    assert backend.created_quotes == []
    assert backend.created_payouts == []


def test_holds_over_weekly_cap(tmp_path):
    backend = FakeBackend(
        rules=[rule(weekly_cap=150_000)],
        payouts=[payout(amount=100_000, status="settled", created_at=iso(NOW))],
    )
    state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "held"
    assert outcome.reason == "WEEKLY_CAP"
    assert state.holds[0]["spent_usdc"] == 100_000
    assert backend.created_payouts == []


def test_unknown_payout_counts_toward_the_weekly_cap(tmp_path):
    backend = FakeBackend(
        rules=[rule(weekly_cap=150_000)],
        payouts=[payout(amount=100_000, status="unknown", created_at=iso(NOW))],
    )
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]
    assert outcome.action == "held"
    assert outcome.reason == "WEEKLY_CAP"


def test_holds_when_payee_is_not_allowlisted(tmp_path):
    backend = FakeBackend(rules=[rule(allowlist=("someone_else",))])
    _state, notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "held"
    assert outcome.reason == "PAYEE_NOT_ALLOWED"
    assert notifier.events[0]["reason"] == "PAYEE_NOT_ALLOWED"


def test_holds_when_rule_is_expired(tmp_path):
    backend = FakeBackend(rules=[rule(expires_at="2026-11-01T00:00:00Z")])
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]
    assert outcome.action == "held"
    assert outcome.reason == "RULE_EXPIRED"


def test_holds_when_rule_is_missing(tmp_path):
    backend = FakeBackend(rules=[])
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]
    assert outcome.action == "held"
    assert outcome.reason == "RULE_MISSING"


def test_defers_when_desk_is_paused(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.desk["paused"] = True
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())
    original_due = state.get_schedule("sch_1").due_at

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "deferred"
    assert outcome.reason == "DESK_PAUSED"
    assert backend.created_quotes == []
    assert state.get_schedule("sch_1").due_at == original_due
    assert notifier.types() == ["schedule.deferred"]


def test_defers_when_quote_reports_no_cngn_inventory(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.quote_error = BackendError(
        "DESK_INVENTORY", "desk cNGN inventory is below the payout amount", retryable=True
    )
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())
    original_due = state.get_schedule("sch_1").due_at

    outcome = runner.run_once().outcomes[0]
    assert outcome.action == "deferred"
    assert outcome.reason == "DESK_INVENTORY"
    assert state.get_schedule("sch_1").due_at == original_due
    assert parse_dt(state.get_schedule("sch_1").defer_until) > NOW
    assert backend.created_payouts == []
    assert "schedule.deferred" in notifier.types()


def test_does_not_precheck_desk_inventory(tmp_path):
    """The desk syncs lazily; a 0 in /v1/desk/state must not block a quote."""
    backend = FakeBackend(rules=[rule()])
    backend.desk["cngn"] = 0
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "built"
    assert backend.created_quotes, "the worker must let the desk quote"

    # And a desk that stays empty defers via the quote, without a payout.
    backend2 = FakeBackend(rules=[rule()])
    backend2.quote_error = BackendError("DESK_INVENTORY", "short", retryable=True)
    _state2, _notifier2, runner2 = make_runner(tmp_path / "b", backend2, make_schedule())
    assert runner2.run_once().outcomes[0].action == "deferred"


def test_selects_the_highest_rule_version(tmp_path):
    old = rule(rule_id="rule_old", version=1, per_payout_cap=50_000)
    new = rule(rule_id="rule_new", version=2, per_payout_cap=500_000)
    backend = FakeBackend(rules=[old, new])
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    outcome = runner.run_once().outcomes[0]
    assert outcome.action == "built"


# --------------------------------------------------------------- deferral policy
def test_retryable_desk_error_defers_without_consuming_the_day(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.quote_error = BackendError("DESK_INVENTORY", "desk is short cNGN", retryable=True)
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())
    original_due = state.get_schedule("sch_1").due_at

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["deferred"]
    assert summary.outcomes[0].reason == "DESK_INVENTORY"
    schedule = state.get_schedule("sch_1")
    assert schedule.due_at == original_due
    assert parse_dt(schedule.defer_until) > NOW
    assert notifier.types() == ["schedule.deferred"]
    assert backend.created_payouts == []

    # The deferral window keeps the next pass from hammering the desk.
    assert runner.run_once().due == 0


def test_non_retryable_quote_error_is_a_hold(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.quote_error = BackendError("VALIDATION", "bad payee", retryable=False)
    state, notifier, runner = make_runner(tmp_path, backend, make_schedule())

    summary = runner.run_once()

    assert summary.errors == []
    assert [o.action for o in summary.outcomes] == ["held"]
    assert summary.outcomes[0].reason == "VALIDATION"
    assert state.holds[0]["reason"] == "VALIDATION"
    assert notifier.types() == ["payout.held"]
    # The occurrence was consumed: a bad payee does not spin forever.
    assert parse_dt(state.get_schedule("sch_1").due_at) > NOW


def test_unexpected_store_error_is_reported_without_killing_the_run(tmp_path):
    backend = FakeBackend(rules=[rule()])

    def boom(_payer):
        raise RuntimeError("sqlite is locked")

    backend.list_rules = boom  # type: ignore[method-assign]
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    summary = runner.run_once()

    assert summary.ok is False
    assert any("sqlite is locked" in error for error in summary.errors)


def test_unexpected_error_after_auto_submit_is_never_retried(tmp_path):
    backend = FakeBackend(rules=[rule()])
    backend.payout_error = RuntimeError("connection reset by peer")
    state, notifier, runner = make_runner(
        tmp_path,
        backend,
        make_schedule(auto_submit=True),
        settings=RunnerSettings(auto_submit=True),
    )

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["uncertain"]
    assert summary.outcomes[0].reason == "UNEXPECTED_ERROR"
    assert "payout.unknown" in notifier.types()
    assert notifier.events[-1]["severity"] == "critical"
    assert parse_dt(state.get_schedule("sch_1").due_at) > NOW

    # A second pass must not try again.
    assert backend.called("create_payout") and len(backend.called("create_payout")) == 1
    runner.run_once()
    assert len(backend.called("create_payout")) == 1


def test_payout_returned_unknown_is_not_retried(tmp_path):
    backend = FakeBackend(rules=[rule()], payout_status="unknown")
    state, notifier, runner = make_runner(
        tmp_path,
        backend,
        make_schedule(auto_submit=True),
        settings=RunnerSettings(auto_submit=True),
    )

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["uncertain"]
    assert summary.outcomes[0].reason == "UNKNOWN_OUTCOME"
    assert "payout.unknown" in notifier.types()
    assert parse_dt(state.get_schedule("sch_1").due_at) > NOW

    runner.run_once()
    assert len(backend.called("create_payout")) == 1


def test_unfinished_run_is_marked_uncertain_and_not_retried(tmp_path):
    backend = FakeBackend(rules=[rule()])
    schedule = make_schedule()
    state, notifier, runner = make_runner(tmp_path, backend, schedule)
    # Simulate a crash after the claim but before the payout.
    assert state.begin_run(schedule.id, schedule.due_at) is True

    summary = runner.run_once()

    assert [o.action for o in summary.outcomes] == ["uncertain"]
    assert summary.outcomes[0].reason == "UNFINISHED_RUN"
    assert backend.created_payouts == []
    assert "schedule.uncertain" in notifier.types()
    assert notifier.events[0]["severity"] == "critical"
    assert parse_dt(state.get_schedule("sch_1").due_at) > NOW


def test_unknown_payouts_are_reported_once_and_never_submitted(tmp_path):
    backend = FakeBackend(
        rules=[rule()],
        payouts=[payout(payout_id="pay_unknown", status="unknown")],
    )
    _state, notifier, runner = make_runner(
        tmp_path, backend, make_schedule(due_at=iso(NOW + timedelta(days=3)))
    )

    first = runner.run_once()
    second = runner.run_once()

    assert first.unknown_reviewed == 1
    assert [e for e in notifier.events if e["type"] == "payout.unknown"][0]["payout_id"] == "pay_unknown"
    unknown_events = [e for e in notifier.events if e["type"] == "payout.unknown"]
    assert len(unknown_events) == 1, "unknown payouts must be notified exactly once"
    assert second.unknown_reviewed == 1
    assert backend.called("create_payout") == []


def test_reconcile_covers_all_payers_in_state(tmp_path):
    backend = FakeBackend(
        rules=[rule(payer="payer"), rule(payer="payer_b", rule_id="rule_b")],
        payouts=[
            payout(payout_id="pay_a", payer="payer", status="unknown"),
            payout(payout_id="pay_b", payer="payer_b", status="unknown"),
        ],
    )
    state = WorkerState(tmp_path / "state.json").load()
    state.upsert_schedule(make_schedule(id="sch_a", payer="payer", due_at=iso(NOW + timedelta(days=3))))
    state.upsert_schedule(
        make_schedule(
            id="sch_b",
            payer="payer_b",
            payee_id="payee_b",
            due_at=iso(NOW + timedelta(days=3)),
        )
    )
    state.save()
    notifier = RecordingNotifier()
    runner = Runner(backend, state, notifier, clock=lambda: NOW)

    reviewed = runner.reconcile_unknown()

    assert reviewed == 2
    ids = {e["payout_id"] for e in notifier.events if e["type"] == "payout.unknown"}
    assert ids == {"pay_a", "pay_b"}


# -------------------------------------------------------------------- dry run
def test_dry_run_plans_without_building_or_advancing(tmp_path):
    backend = FakeBackend(rules=[rule()])
    state, notifier, runner = make_runner(
        tmp_path, backend, make_schedule(), settings=RunnerSettings(dry_run=True)
    )
    original_due = state.get_schedule("sch_1").due_at

    outcome = runner.run_once().outcomes[0]

    assert outcome.action == "planned"
    assert outcome.quote_id == "q_1"
    assert backend.created_quotes and backend.created_payouts == []
    assert state.get_schedule("sch_1").due_at == original_due
    assert notifier.types() == ["schedule.planned"]

    # Still due on the next dry run.
    assert runner.run_once().due == 1


# -------------------------------------------------------------------- refresh
def test_refresh_quotes_keeps_the_interface(tmp_path):
    backend = FakeBackend(rules=[rule()])
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    snapshot = runner.refresh_quotes()

    assert snapshot["mode"] == "fixed"
    assert snapshot["refreshed"] == 0
    assert snapshot["ok"] is True
    assert snapshot["rate_micro"] == backend.rate_micro


def test_refresh_quotes_survives_desk_errors(tmp_path):
    backend = FakeBackend(rules=[rule()])

    def boom():
        raise BackendError("DESK_PAUSED", "down")

    backend.desk_state = boom  # type: ignore[method-assign]
    _state, _notifier, runner = make_runner(tmp_path, backend, make_schedule())

    snapshot = runner.refresh_quotes()
    assert snapshot["ok"] is False
    assert snapshot["error"] == "DESK_PAUSED"


# ------------------------------------------------------------------ multi-payer
def test_each_payer_uses_its_own_rule_and_header(tmp_path):
    backend = FakeBackend(
        rules=[
            rule(payer="payer", per_payout_cap=500_000),
            rule(payer="payer_b", rule_id="rule_b", per_payout_cap=50_000),
        ]
    )
    state = WorkerState(tmp_path / "state.json").load()
    state.upsert_schedule(make_schedule(id="sch_a", payer="payer"))
    state.upsert_schedule(
        make_schedule(
            id="sch_b",
            payer="payer_b",
            payee_id="payee_b",
            due_at=iso(NOW - timedelta(minutes=30)),
        )
    )
    state.save()
    notifier = RecordingNotifier()
    runner = Runner(backend, state, notifier, settings=RunnerSettings(), clock=lambda: NOW)

    summary = runner.run_once()

    by_schedule = {o.schedule_id: o for o in summary.outcomes}
    assert by_schedule["sch_a"].action == "built"
    assert by_schedule["sch_b"].action == "held"  # payer_b's cap is 0.05 USDC
    assert by_schedule["sch_b"].reason == "OVER_CAP"
    assert {call[1] for call in backend.called("list_rules")} == {"payer", "payer_b"}
    assert {call[3] for call in backend.called("create_quote")} == {"payer"}
    assert {call[3] for call in backend.called("create_payout")} == {"payer"}

@pytest.mark.parametrize("cadence", ["daily", "weekly", "monthly", "once"])
def test_cadence_advances_after_a_run(tmp_path, cadence):
    backend = FakeBackend(rules=[rule()])
    schedule = make_schedule(cadence=cadence)
    state, _notifier, runner = make_runner(tmp_path, backend, schedule)

    runner.run_once()

    after = state.get_schedule("sch_1")
    if cadence == "once":
        assert after.due_at is None
        assert after.active is False
    else:
        assert parse_dt(after.due_at) > NOW
