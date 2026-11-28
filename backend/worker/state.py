"""Worker state: schedules, run log, holds, and a lock.

The API DB belongs to B1, so the worker keeps its own state in a JSON file
(``NR_WORKER_STATE``, default ``backend/var/worker/state.json``). Writes are
atomic (temp file + ``os.replace``) and guarded by an ``fcntl`` lock, because the
scheduler may be run twice by accident and a duplicated payout is worse than a
missed one.

Idempotency model
-----------------
A *run key* is ``"<schedule_id>@<due_at>"``. Before doing anything that can move
money the runner writes ``state="started"``. If the process dies mid-run the key
stays ``started``; the next pass refuses to act on it again and emits an
uncertainty notification for a human. A ``deferred`` run may be retried (nothing
was submitted), which is how a desk inventory blip does not consume the day.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .models import Schedule, iso, parse_dt, utcnow

log = logging.getLogger("nairarail.worker.state")

STATE_VERSION = 1
MAX_RUNS = 1000
MAX_HOLDS = 500
CADENCES = ("once", "daily", "weekly", "monthly")


class StateError(RuntimeError):
    """State could not be read or written. The worker fails closed."""


def add_months(dt: datetime, months: int) -> datetime:
    """Add calendar months, clamping the day to the end of the target month."""
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def next_due_after(due: datetime, cadence: str) -> datetime | None:
    """The next occurrence strictly after ``due``. ``once`` returns ``None``."""
    cadence = (cadence or "weekly").lower()
    if cadence == "once":
        return None
    if cadence == "daily":
        return due + timedelta(days=1)
    if cadence == "weekly":
        return due + timedelta(weeks=1)
    if cadence == "monthly":
        return add_months(due, 1)
    raise ValueError(f"unknown cadence: {cadence!r} (expected one of {CADENCES})")


def schedule_key(schedule_id: str, due_at: str | None) -> str:
    return f"{schedule_id}@{due_at or 'unscheduled'}"


class WorkerState:
    """JSON-backed worker state with atomic writes and an exclusive lock."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self._data: dict[str, Any] = self._empty()

    # ------------------------------------------------------------------ basics
    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "schedules": {},
            "runs": {},
            "holds": [],
            "notified_unknown": {},
            "updated_at": None,
        }

    def load(self) -> "WorkerState":
        if not self.path.exists():
            self._data = self._empty()
            return self
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"cannot read worker state {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise StateError(f"worker state {self.path} is not a JSON object")
        data = self._empty()
        data.update(raw)
        for key in ("schedules", "runs", "notified_unknown"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        if not isinstance(data.get("holds"), list):
            data["holds"] = []
        self._data = data
        return self

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data["version"] = STATE_VERSION
        self._data["updated_at"] = iso(utcnow())
        payload = json.dumps(self._data, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        except OSError as exc:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise StateError(f"cannot write worker state {self.path}: {exc}") from exc

    @contextmanager
    def locked(self, timeout: float = 10.0) -> Iterator["WorkerState"]:
        """Exclusive advisory lock; released automatically if the process dies."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+")
        try:
            import fcntl

            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StateError(
                            f"worker state is locked by another process: {self.lock_path}"
                        )
                    time.sleep(0.05)
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()} {iso(utcnow())}\n")
            handle.flush()
            try:
                yield self
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    # -------------------------------------------------------------- schedules
    @property
    def schedules(self) -> dict[str, dict[str, Any]]:
        return self._data["schedules"]

    def list_schedules(self) -> list[Schedule]:
        return [
            Schedule.from_dict(raw)
            for raw in self._data["schedules"].values()
            if isinstance(raw, dict)
        ]

    def get_schedule(self, schedule_id: str) -> Schedule | None:
        raw = self._data["schedules"].get(schedule_id)
        return Schedule.from_dict(raw) if isinstance(raw, dict) else None

    def upsert_schedule(self, schedule: Schedule) -> None:
        if not schedule.id:
            raise StateError("schedule id is required")
        if (schedule.cadence or "").lower() not in CADENCES:
            raise StateError(
                f"schedule {schedule.id}: cadence must be one of {CADENCES}"
            )
        self._data["schedules"][schedule.id] = schedule.to_dict()

    def remove_schedule(self, schedule_id: str) -> bool:
        return self._data["schedules"].pop(schedule_id, None) is not None

    def due_schedules(self, now: datetime | None = None) -> list[Schedule]:
        now = now or utcnow()
        due = [s for s in self.list_schedules() if s.is_due(now)]
        due.sort(key=lambda s: (parse_dt(s.due_at) or now, s.id))
        return due

    # ------------------------------------------------------------------- runs
    def begin_run(self, schedule_id: str, due_at: str | None) -> bool:
        """Claim an occurrence. Returns ``False`` if it is already in flight/done."""
        key = schedule_key(schedule_id, due_at)
        existing = self._data["runs"].get(key)
        if isinstance(existing, dict) and existing.get("state") in {
            "started",
            "done",
            "uncertain",
        }:
            return False
        self._data["runs"][key] = {
            "schedule_id": schedule_id,
            "due_at": due_at,
            "state": "started",
            "started_at": iso(utcnow()),
            "attempts": int((existing or {}).get("attempts", 0)) + 1
            if isinstance(existing, dict)
            else 1,
        }
        self.save()
        return True

    def finish_run(
        self,
        schedule_id: str,
        due_at: str | None,
        *,
        state: str,
        outcome: str | None = None,
        payout_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        key = schedule_key(schedule_id, due_at)
        record = self._data["runs"].get(key) or {}
        record.update(
            {
                "schedule_id": schedule_id,
                "due_at": due_at,
                "state": state,
                "outcome": outcome,
                "payout_id": payout_id,
                "reason": reason,
                "finished_at": iso(utcnow()),
            }
        )
        self._data["runs"][key] = record
        self._trim_runs()
        self.save()

    def run_record(self, schedule_id: str, due_at: str | None) -> dict[str, Any] | None:
        record = self._data["runs"].get(schedule_key(schedule_id, due_at))
        return dict(record) if isinstance(record, dict) else None

    def _trim_runs(self) -> None:
        runs = self._data["runs"]
        if len(runs) <= MAX_RUNS:
            return
        ordered = sorted(
            runs.items(),
            key=lambda item: str(item[1].get("started_at") or ""),
            reverse=True,
        )
        self._data["runs"] = dict(ordered[:MAX_RUNS])

    # ------------------------------------------------------------ advancement
    def advance_schedule(
        self,
        schedule_id: str,
        *,
        due_at: str | None,
        outcome: str,
        payout_id: str | None = None,
        now: datetime | None = None,
    ) -> Schedule | None:
        """Record the result and move ``due_at`` to the next occurrence."""
        now = now or utcnow()
        schedule = self.get_schedule(schedule_id)
        if schedule is None:
            return None
        due_dt = parse_dt(due_at)
        schedule.last_run_at = iso(now)
        schedule.last_due_at = due_at
        schedule.last_payout_id = payout_id or schedule.last_payout_id
        schedule.last_outcome = outcome
        schedule.defer_until = None
        schedule.attempts = 0
        if due_dt is not None:
            following = next_due_after(due_dt, schedule.cadence)
            # Skip occurrences missed while the worker was down; never burst-pay
            # several weeks of a schedule in one loop.
            while following is not None and following <= now:
                following = next_due_after(following, schedule.cadence)
            if following is None:
                schedule.due_at = None
                schedule.active = False
            else:
                schedule.due_at = iso(following)
        self._data["schedules"][schedule.id] = schedule.to_dict()
        self.save()
        return schedule

    def defer_schedule(
        self, schedule_id: str, *, seconds: int, now: datetime | None = None
    ) -> Schedule | None:
        now = now or utcnow()
        schedule = self.get_schedule(schedule_id)
        if schedule is None:
            return None
        schedule.defer_until = iso(now + timedelta(seconds=max(1, seconds)))
        schedule.attempts += 1
        schedule.last_outcome = "deferred"
        self._data["schedules"][schedule.id] = schedule.to_dict()
        self.save()
        return schedule

    # ------------------------------------------------------------------ holds
    def record_hold(self, hold: dict[str, Any]) -> None:
        entry = dict(hold)
        entry.setdefault("at", iso(utcnow()))
        self._data["holds"].append(entry)
        if len(self._data["holds"]) > MAX_HOLDS:
            self._data["holds"] = self._data["holds"][-MAX_HOLDS:]
        self.save()

    @property
    def holds(self) -> list[dict[str, Any]]:
        return list(self._data["holds"])

    # -------------------------------------------------------- unknown dedupe
    def mark_unknown_notified(self, payout_id: str) -> bool:
        """Return ``True`` the first time we notify about this unknown payout."""
        seen = self._data["notified_unknown"]
        if payout_id in seen:
            return False
        seen[payout_id] = iso(utcnow())
        if len(seen) > MAX_RUNS:
            ordered = sorted(seen.items(), key=lambda item: item[1], reverse=True)
            self._data["notified_unknown"] = dict(ordered[:MAX_RUNS])
        self.save()
        return True

    def as_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._data))


def default_state_path() -> Path:
    env = os.environ.get("NR_WORKER_STATE")
    if env:
        return Path(env)
    # Keep runtime state inside the worker's own directory so it is covered by
    # backend/worker/var/.gitignore and never committed by accident.
    return Path(__file__).resolve().parent / "var" / "state.json"


def load_state(path: str | os.PathLike[str] | None = None) -> WorkerState:
    return WorkerState(path or default_state_path()).load()
