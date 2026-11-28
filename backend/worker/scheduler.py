"""Scheduler loop: ``--once`` and a plain interval.

Deliberately small. There is no cron parser and no queue: one process, one lock,
one pass at a time. The pass is idempotent because the runner claims a run key in
state before touching money, and the lock stops a second copy of the worker from
doing the same pass.

The loop reloads state from disk every tick so ``--add-schedule`` edits made by
another process are picked up without a restart.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .models import RunSummary, iso, utcnow
from .runner import Runner
from .state import StateError, WorkerState

log = logging.getLogger("nairarail.worker.scheduler")

MIN_INTERVAL = 5.0


@dataclass
class LoopResult:
    iterations: int = 0
    summaries: list[dict[str, Any]] = field(default_factory=list)
    stopped: str | None = None

    @property
    def ok(self) -> bool:
        return all(summary.get("ok", False) for summary in self.summaries)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "iterations": self.iterations,
            "stopped": self.stopped,
            "summaries": self.summaries,
        }


def run_pass(runner: Runner, state: WorkerState, *, reconcile: bool = True) -> RunSummary:
    """One locked, idempotent pass."""
    with state.locked():
        state.load()
        # The runner keeps a reference to the same object, which load() refreshes
        # in place, so schedules edited by another process are visible here.
        return runner.run_once(reconcile=reconcile)


def run_loop(
    runner: Runner,
    state: WorkerState,
    *,
    interval: float = 60.0,
    max_iterations: int | None = None,
    stop_event: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    on_summary: Callable[[RunSummary, int], None] | None = None,
) -> LoopResult:
    """Run passes until ``max_iterations`` or a stop event.

    ``interval`` is measured between the *start* of passes, so a slow pass does
    not stack up a backlog.
    """
    if interval < MIN_INTERVAL:
        raise ValueError(f"interval must be >= {MIN_INTERVAL}s, got {interval}")
    stop_event = stop_event or threading.Event()
    result = LoopResult()

    while not stop_event.is_set():
        started = time.monotonic()
        result.iterations += 1
        try:
            summary = run_pass(runner, state)
            result.summaries.append(summary.to_dict())
            if on_summary is not None:
                on_summary(summary, result.iterations)
            if summary.errors:
                log.error("pass %d finished with errors: %s", result.iterations, summary.errors)
        except StateError as exc:
            # Another process holds the lock. Skip; do not queue a duplicate pass.
            log.warning("pass %d skipped: %s", result.iterations, exc)
            result.summaries.append(
                {"ok": False, "skipped": True, "reason": str(exc), "at": iso(utcnow())}
            )
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            log.exception("pass %d failed", result.iterations)
            result.summaries.append(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "at": iso(utcnow()),
                }
            )

        if max_iterations is not None and result.iterations >= max_iterations:
            result.stopped = "max_iterations"
            break
        if stop_event.is_set():
            result.stopped = "stop_event"
            break

        elapsed = time.monotonic() - started
        sleep(max(0.0, interval - elapsed))

    if result.stopped is None:
        result.stopped = "stop_event"
    return result


def install_signal_handlers(stop_event: threading.Event) -> None:
    def _handle(signum: int, _frame: Any) -> None:
        log.info("signal %s received; finishing the current pass", signum)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):  # not in the main thread
            pass


def serve(
    runner: Runner,
    state: WorkerState,
    *,
    interval: float = 60.0,
    max_iterations: int | None = None,
    on_summary: Callable[[RunSummary, int], None] | None = None,
) -> LoopResult:
    stop_event = threading.Event()
    install_signal_handlers(stop_event)
    return run_loop(
        runner,
        state,
        interval=interval,
        max_iterations=max_iterations,
        stop_event=stop_event,
        on_summary=on_summary,
    )


def json_line(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def iter_lines(payloads: Iterable[dict[str, Any]]) -> Iterable[str]:
    for payload in payloads:
        yield json_line(payload)
