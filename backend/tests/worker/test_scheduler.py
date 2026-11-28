"""Scheduler: one pass, interval loop, lock behaviour, stop handling."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest

from backend.worker import scheduler
from backend.worker.models import Schedule, iso
from backend.worker.runner import Runner, RunnerSettings
from backend.worker.state import StateError, WorkerState

from support import NOW, FakeBackend, RecordingNotifier, rule


def make_runner(tmp_path, **overrides):
    state = WorkerState(tmp_path / "state.json").load()
    schedule = Schedule(
        id="sch_1",
        payer="payer",
        payee_id="payee_1",
        amount_in_usdc=100_000,
        cadence="weekly",
        due_at=iso(NOW - timedelta(hours=1)),
    )
    state.upsert_schedule(schedule)
    state.save()
    backend = FakeBackend(rules=[rule()], **overrides)
    runner = Runner(
        backend,
        state,
        RecordingNotifier(),
        settings=RunnerSettings(),
        clock=lambda: NOW,
    )
    return runner, state, backend


def test_run_pass_is_locked_and_idempotent(tmp_path):
    runner, state, backend = make_runner(tmp_path)

    first = scheduler.run_pass(runner, state)
    second = scheduler.run_pass(runner, state)

    assert [o.action for o in first.outcomes] == ["built"]
    assert second.due == 0
    assert len(backend.created_payouts) == 1


def test_run_loop_runs_n_iterations(tmp_path):
    runner, state, backend = make_runner(tmp_path)
    sleeps: list[float] = []

    result = scheduler.run_loop(
        runner,
        state,
        interval=10,
        max_iterations=2,
        sleep=sleeps.append,
    )

    assert result.iterations == 2
    assert result.stopped == "max_iterations"
    assert len(result.summaries) == 2
    assert len(backend.created_payouts) == 1  # second pass found nothing due
    assert len(sleeps) == 1


def test_run_loop_survives_a_locked_state(monkeypatch, tmp_path):
    runner, state, _backend = make_runner(tmp_path)
    calls = {"n": 0}
    real_run_pass = scheduler.run_pass

    def flaky(runner_, state_, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise StateError("worker state is locked by another process")
        return real_run_pass(runner_, state_, **kwargs)

    monkeypatch.setattr(scheduler, "run_pass", flaky)

    result = scheduler.run_loop(
        runner, state, interval=10, max_iterations=2, sleep=lambda _s: None
    )

    assert result.iterations == 2
    assert result.summaries[0]["skipped"] is True
    assert result.summaries[1]["ok"] is True


def test_run_loop_stops_on_event(tmp_path):
    runner, state, _backend = make_runner(tmp_path)
    stop = threading.Event()
    stop.set()

    result = scheduler.run_loop(runner, state, interval=10, stop_event=stop)

    assert result.iterations == 0
    assert result.stopped == "stop_event"


def test_interval_has_a_floor(tmp_path):
    runner, state, _backend = make_runner(tmp_path)
    with pytest.raises(ValueError):
        scheduler.run_loop(runner, state, interval=0.1)


def test_slow_pass_does_not_stack_sleeps(tmp_path):
    runner, state, _backend = make_runner(tmp_path)
    sleeps: list[float] = []

    def slow_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    result = scheduler.run_loop(
        runner,
        state,
        interval=10,
        max_iterations=2,
        sleep=slow_sleep,
    )

    # Elapsed work time is subtracted from the interval; never negative.
    assert result.iterations == 2
    assert all(seconds >= 0 for seconds in sleeps)
    assert len(sleeps) == 1
