"""State file: atomic save, due logic, run-key idempotency, unknown dedupe."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.worker.models import Schedule, iso, parse_dt
from backend.worker.state import (
    StateError,
    WorkerState,
    add_months,
    next_due_after,
    schedule_key,
)

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)


def state_at(tmp_path) -> WorkerState:
    return WorkerState(tmp_path / "state.json").load()


def schedule(**overrides) -> Schedule:
    defaults = dict(
        id="sch_1",
        payer="payer",
        payee_id="payee_1",
        amount_in_usdc=100_000,
        cadence="weekly",
        due_at=iso(NOW - timedelta(hours=1)),
    )
    defaults.update(overrides)
    return Schedule(**defaults)


# ------------------------------------------------------------------ calendar math
@pytest.mark.parametrize(
    "due, cadence, expected",
    [
        (datetime(2026, 11, 28, tzinfo=timezone.utc), "daily", datetime(2026, 11, 29, tzinfo=timezone.utc)),
        (datetime(2026, 11, 28, tzinfo=timezone.utc), "weekly", datetime(2026, 12, 5, tzinfo=timezone.utc)),
        (datetime(2026, 11, 28, tzinfo=timezone.utc), "monthly", datetime(2026, 12, 28, tzinfo=timezone.utc)),
        (datetime(2026, 11, 28, tzinfo=timezone.utc), "once", None),
    ],
)
def test_next_due_after(due, cadence, expected):
    assert next_due_after(due, cadence) == expected


def test_add_months_clamps_the_day():
    assert add_months(datetime(2026, 1, 31, tzinfo=timezone.utc), 1) == datetime(
        2026, 2, 28, tzinfo=timezone.utc
    )
    assert add_months(datetime(2028, 1, 31, tzinfo=timezone.utc), 1) == datetime(
        2028, 2, 29, tzinfo=timezone.utc
    )
    assert add_months(datetime(2026, 12, 15, tzinfo=timezone.utc), 1) == datetime(
        2027, 1, 15, tzinfo=timezone.utc
    )


def test_unknown_cadence_is_rejected():
    with pytest.raises(ValueError):
        next_due_after(NOW, "fortnightly")


# --------------------------------------------------------------------- persistence
def test_roundtrip_is_atomic_and_keeps_schedules(tmp_path):
    path = tmp_path / "nested" / "state.json"
    state = WorkerState(path).load()
    state.upsert_schedule(schedule())
    state.save()

    raw = json.loads(path.read_text())
    assert raw["version"] == 1
    assert "sch_1" in raw["schedules"]

    reloaded = WorkerState(path).load()
    assert reloaded.get_schedule("sch_1").payer == "payer"
    # The temp files are cleaned up by replace.
    assert not list(path.parent.glob("*.tmp"))


def test_corrupt_state_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    with pytest.raises(StateError):
        WorkerState(path).load()


def test_bad_schedule_cadence_is_rejected(tmp_path):
    state = state_at(tmp_path)
    with pytest.raises(StateError):
        state.upsert_schedule(schedule(cadence="sometimes"))


# ------------------------------------------------------------------------- due
def test_due_schedules_sorted_and_filtered(tmp_path):
    state = state_at(tmp_path)
    state.upsert_schedule(schedule(id="later", due_at=iso(NOW + timedelta(hours=1))))
    state.upsert_schedule(schedule(id="due_b", due_at=iso(NOW - timedelta(minutes=10))))
    state.upsert_schedule(schedule(id="due_a", due_at=iso(NOW - timedelta(hours=2))))
    state.upsert_schedule(schedule(id="inactive", due_at=iso(NOW - timedelta(days=1)), active=False))
    state.save()

    due = [s.id for s in state.due_schedules(NOW)]

    assert due == ["due_a", "due_b"]


def test_defer_window_suppresses_due(tmp_path):
    state = state_at(tmp_path)
    state.upsert_schedule(schedule())
    state.save()

    state.defer_schedule("sch_1", seconds=300, now=NOW)

    assert state.due_schedules(NOW) == []
    assert state.due_schedules(NOW + timedelta(seconds=301))


def test_advance_skips_occurrences_missed_while_down(tmp_path):
    state = state_at(tmp_path)
    state.upsert_schedule(
        schedule(due_at=iso(datetime(2026, 1, 1, 9, tzinfo=timezone.utc)))
    )
    state.save()

    advanced = state.advance_schedule(
        "sch_1",
        due_at=iso(datetime(2026, 1, 1, 9, tzinfo=timezone.utc)),
        outcome="settled",
        now=datetime(2026, 2, 20, 9, tzinfo=timezone.utc),
    )

    assert parse_dt(advanced.due_at) == datetime(2026, 2, 26, 9, tzinfo=timezone.utc)


def test_once_schedule_deactivates_after_advance(tmp_path):
    state = state_at(tmp_path)
    state.upsert_schedule(schedule(cadence="once"))
    state.save()

    advanced = state.advance_schedule("sch_1", due_at=schedule().due_at, outcome="settled", now=NOW)

    assert advanced.active is False
    assert advanced.due_at is None


# --------------------------------------------------------------------- run keys
def test_run_key_is_claimed_once_and_released_when_deferred(tmp_path):
    state = state_at(tmp_path)
    due = schedule().due_at
    assert schedule_key("sch_1", due) == f"sch_1@{due}"

    assert state.begin_run("sch_1", due) is True
    assert state.begin_run("sch_1", due) is False

    state.finish_run("sch_1", due, state="done", outcome="settled")
    assert state.begin_run("sch_1", due) is False

    # A deferred attempt may be retried: nothing was submitted.
    other_due = iso(NOW + timedelta(days=7))
    assert state.begin_run("sch_1", other_due) is True
    state.finish_run("sch_1", other_due, state="deferred", outcome="deferred")
    assert state.begin_run("sch_1", other_due) is True


def test_run_log_records_the_outcome(tmp_path):
    state = state_at(tmp_path)
    due = schedule().due_at
    state.begin_run("sch_1", due)
    state.finish_run("sch_1", due, state="done", outcome="built", payout_id="pay_1")

    record = state.run_record("sch_1", due)
    assert record["state"] == "done"
    assert record["outcome"] == "built"
    assert record["payout_id"] == "pay_1"
    assert record["finished_at"].endswith("Z")


def test_holds_are_recorded_and_bounded(tmp_path):
    state = state_at(tmp_path)
    for index in range(3):
        state.record_hold({"reason": "RATE_TOO_LOW", "index": index})
    assert [h["index"] for h in state.holds] == [0, 1, 2]
    assert all(h["at"].endswith("Z") for h in state.holds)


def test_unknown_payouts_are_notified_once(tmp_path):
    state = state_at(tmp_path)
    assert state.mark_unknown_notified("pay_1") is True
    assert state.mark_unknown_notified("pay_1") is False
    assert state.mark_unknown_notified("pay_2") is True
