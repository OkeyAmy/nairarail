"""Rule/schedule runner.

One pass does three things:

1. ``refresh_quotes()`` — a no-op for the fixed-rate desk, kept as the interface
   where a dynamic rate source will land.
2. ``run_due_rules()`` — for each due schedule: check the payer's rule, quote,
   then either build/submit or **hold** (rate below the payer's minimum, amount
   over a cap, payee not allowed, rule expired, desk paused).
3. ``reconcile_unknown()`` — surface payouts in ``unknown`` and never submit them
   again. The worker has no submit method at all; auto-submit happens inside
   ``POST /v1/payouts`` and only for the occurrence the runner just claimed.

Failure discipline: the run key is written *before* anything that can move money.
A crash leaves the occurrence ``started``, which becomes ``uncertain`` on the next
pass: a human checks it, the worker does not guess.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

from .models import (
    SPEND_STATUSES,
    Outcome,
    PayoutView,
    QuoteView,
    RuleView,
    RunSummary,
    Schedule,
    base_units_to_usdc,
    iso,
    iter_payout_spend,
    utcnow,
    week_start,
)
from .notify import Notifier, build_event
from .ports import BackendError
from .state import WorkerState

log = logging.getLogger("nairarail.worker.runner")


@dataclass(frozen=True)
class RunnerSettings:
    #: Master switch for ``auto_submit`` on the payout request. Off by default:
    #: a worker builds, a human or the console submits. Set
    #: ``NR_WORKER_AUTO_SUBMIT=1`` for the dev demo.
    auto_submit: bool = False
    #: How long to wait after a retryable, pre-submission failure.
    defer_seconds: int = 300
    #: A payout in ``unknown`` is notified once, never re-submitted.
    notify_unknown: bool = True
    #: Safety valve: never build more than this many payouts in one pass.
    max_per_run: int = 50
    #: Evaluate without claiming or writing anything.
    dry_run: bool = False

    @classmethod
    def from_env(cls) -> "RunnerSettings":
        import os

        raw = os.environ.get("NR_WORKER_AUTO_SUBMIT")
        auto = (
            raw.strip().lower() in {"1", "true", "yes", "on"} if raw is not None else False
        )
        try:
            defer = int(os.environ.get("NR_WORKER_DEFER_SECONDS", "300"))
        except ValueError:
            defer = 300
        try:
            max_per_run = int(os.environ.get("NR_WORKER_MAX_PER_RUN", "50"))
        except ValueError:
            max_per_run = 50
        return cls(
            auto_submit=auto,
            defer_seconds=max(1, defer),
            max_per_run=max(1, max_per_run),
        )


class Runner:
    def __init__(
        self,
        backend: Any,
        state: WorkerState,
        notifier: Notifier | None = None,
        *,
        settings: RunnerSettings | None = None,
        clock=utcnow,
    ) -> None:
        self.backend = backend
        self.state = state
        self.notifier = notifier or Notifier()
        self.settings = settings or RunnerSettings()
        self.clock = clock
        self._notifications = 0

    # ------------------------------------------------------------- notification
    def _emit(self, event_type: str, *, severity: str = "info", **kwargs: Any) -> bool:
        event = build_event(event_type, severity=severity, **kwargs)
        delivered = self.notifier.notify(event)
        self._notifications += 1
        return delivered

    # ------------------------------------------------------------------ quotes
    def refresh_quotes(self) -> dict[str, Any]:
        """No-op for the fixed-rate desk; kept so a dynamic source can slot in."""
        snapshot: dict[str, Any] = {
            "mode": "fixed",
            "refreshed": 0,
            "at": iso(self.clock()),
        }
        desk_state = getattr(self.backend, "desk_state", None)
        if desk_state is None:
            return snapshot
        payer = next((s.payer for s in self.state.list_schedules()), None)
        try:
            state = self._desk_state(desk_state, payer) or {}
        except BackendError as exc:
            snapshot.update({"ok": False, "error": exc.code, "message": exc.message})
            return snapshot
        for key in ("rate_micro", "spread_bps", "paused", "usdc", "cngn"):
            if key in state:
                snapshot[key] = state[key]
        snapshot["ok"] = True
        return snapshot

    # ---------------------------------------------------------------- due rules
    def run_due_rules(self, now: datetime | None = None) -> list[Outcome]:
        now = now or self.clock()
        outcomes: list[Outcome] = []
        rules_cache: dict[str, list[RuleView]] = {}
        due = self.state.due_schedules(now)
        if len(due) > self.settings.max_per_run:
            log.warning(
                "%d schedules are due; processing %d this pass (NR_WORKER_MAX_PER_RUN)",
                len(due),
                self.settings.max_per_run,
            )
            due = due[: self.settings.max_per_run]
        for schedule in due:
            outcomes.append(self.process_schedule(schedule, now=now, rules_cache=rules_cache))
        return outcomes

    def process_schedule(
        self,
        schedule: Schedule,
        *,
        now: datetime | None = None,
        rules_cache: dict[str, list[RuleView]] | None = None,
    ) -> Outcome:
        now = now or self.clock()
        due_at = schedule.due_at

        if self.settings.dry_run:
            return self._evaluate(schedule, now=now, rules_cache=rules_cache, claim=False)

        if not self.state.begin_run(schedule.id, due_at):
            record = self.state.run_record(schedule.id, due_at) or {}
            if record.get("state") == "started":
                # A previous process died after claiming but before finishing.
                # Money may have moved. Never guess: mark unknown, notify once.
                self.state.finish_run(
                    schedule.id,
                    due_at,
                    state="uncertain",
                    outcome="uncertain",
                    reason="UNFINISHED_RUN",
                )
                self.state.advance_schedule(
                    schedule.id, due_at=due_at, outcome="uncertain", now=now
                )
                self._emit(
                    "schedule.uncertain",
                    severity="critical",
                    payer=schedule.payer,
                    schedule_id=schedule.id,
                    reason="UNFINISHED_RUN",
                    detail=(
                        "A previous worker pass claimed this occurrence and did not "
                        "finish. Check /v1/payouts for a payout before re-running."
                    ),
                )
                return Outcome(
                    schedule_id=schedule.id,
                    due_at=due_at,
                    action="uncertain",
                    reason="UNFINISHED_RUN",
                    detail="previous run did not finish; not retried",
                )
            # Done or already uncertain: stay quiet.
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="skipped",
                reason="ALREADY_PROCESSED",
                detail=str(record.get("outcome") or ""),
            )

        try:
            return self._evaluate(schedule, now=now, rules_cache=rules_cache, claim=True)
        except BackendError as exc:
            # Typed failures that escaped the inner handlers. A retryable one
            # (desk inventory, RPC) defers; a non-retryable one (bad config,
            # rejected payee) becomes a visible hold and consumes the occurrence.
            if exc.retryable:
                self.state.finish_run(
                    schedule.id,
                    due_at,
                    state="deferred",
                    outcome="deferred",
                    reason=exc.code,
                )
                self.state.defer_schedule(
                    schedule.id, seconds=self.settings.defer_seconds, now=now
                )
                self._emit(
                    "schedule.deferred",
                    severity="warning",
                    payer=schedule.payer,
                    schedule_id=schedule.id,
                    reason=exc.code,
                    detail=exc.message,
                )
                return Outcome(
                    schedule_id=schedule.id,
                    due_at=due_at,
                    action="deferred",
                    reason=exc.code,
                    detail=exc.message,
                )
            self._record_hold(
                schedule, due_at, exc.code, exc.message, claim=True
            )
            self.state.finish_run(
                schedule.id, due_at, state="done", outcome="held", reason=exc.code
            )
            self.state.advance_schedule(
                schedule.id, due_at=due_at, outcome="held", now=now
            )
            self._emit(
                "payout.held",
                severity="warning",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason=exc.code,
                detail=exc.message,
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="held",
                reason=exc.code,
                detail=exc.message,
            )

    # ------------------------------------------------------------------ engine
    def _evaluate(
        self,
        schedule: Schedule,
        *,
        now: datetime,
        rules_cache: dict[str, list[RuleView]] | None,
        claim: bool,
    ) -> Outcome:
        due_at = schedule.due_at
        auto_submit_attempted = False

        def hold(reason: str, detail: str | None = None, **extra: Any) -> Outcome:
            self._record_hold(schedule, due_at, reason, detail, claim=claim, **extra)
            if claim:
                self.state.finish_run(
                    schedule.id, due_at, state="done", outcome="held", reason=reason
                )
                self.state.advance_schedule(
                    schedule.id, due_at=due_at, outcome="held", now=now
                )
            self._emit(
                "payout.held",
                severity="warning",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason=reason,
                detail=detail,
                data={
                    "amount_in_usdc": schedule.amount_in_usdc,
                    "payee_id": schedule.payee_id,
                    **{k: v for k, v in extra.items() if v is not None},
                },
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="held",
                reason=reason,
                detail=detail,
                quote_id=extra.get("quote_id"),
                rate_micro=extra.get("rate_micro"),
                amount_out_cngn=extra.get("amount_out_cngn"),
            )

        def defer(reason: str, detail: str | None = None) -> Outcome:
            if claim:
                self.state.finish_run(
                    schedule.id, due_at, state="deferred", outcome="deferred", reason=reason
                )
                self.state.defer_schedule(
                    schedule.id, seconds=self.settings.defer_seconds, now=now
                )
            self._emit(
                "schedule.deferred",
                severity="warning",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason=reason,
                detail=detail,
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="deferred",
                reason=reason,
                detail=detail,
            )

        # ---- 1. rule -------------------------------------------------------
        try:
            rules = self._rules_for(schedule.payer, rules_cache)
        except BackendError as exc:
            if exc.retryable:
                return defer(exc.code, exc.message)
            raise
        rule = self._select_rule(rules)
        if rule is None:
            return hold("RULE_MISSING", "payer has no signed rule")
        if rule.is_expired(now):
            return hold(
                "RULE_EXPIRED",
                f"rule {rule.id} expired at {rule.expires_at}",
            )
        if not rule.allows_payee(schedule.payee_id):
            return hold(
                "PAYEE_NOT_ALLOWED",
                f"payee {schedule.payee_id} is not on rule {rule.id}'s allowlist",
            )
        if rule.per_payout_cap_usdc and schedule.amount_in_usdc > rule.per_payout_cap_usdc:
            return hold(
                "OVER_CAP",
                f"{base_units_to_usdc(schedule.amount_in_usdc)} USDC exceeds the "
                f"per-payout cap of {base_units_to_usdc(rule.per_payout_cap_usdc)} USDC",
                cap_usdc=rule.per_payout_cap_usdc,
            )

        # ---- 2. weekly cap -------------------------------------------------
        if rule.weekly_cap_usdc:
            try:
                week_payouts = self.backend.list_payouts(
                    schedule.payer,
                    statuses=SPEND_STATUSES,
                    since=week_start(now),
                )
            except BackendError as exc:
                if exc.retryable:
                    return defer(exc.code, exc.message)
                raise
            spent = iter_payout_spend(week_payouts, week_start(now))
            if spent + schedule.amount_in_usdc > rule.weekly_cap_usdc:
                return hold(
                    "WEEKLY_CAP",
                    f"{base_units_to_usdc(spent)} USDC already committed this week; "
                    f"adding {base_units_to_usdc(schedule.amount_in_usdc)} USDC exceeds "
                    f"the {base_units_to_usdc(rule.weekly_cap_usdc)} USDC weekly cap",
                    spent_usdc=spent,
                    weekly_cap_usdc=rule.weekly_cap_usdc,
                )

        # ---- 3. desk -------------------------------------------------------
        desk_state = getattr(self.backend, "desk_state", None)
        if desk_state is not None:
            try:
                state = self._desk_state(desk_state, schedule.payer) or {}
            except BackendError as exc:
                if exc.retryable:
                    return defer(exc.code, exc.message)
                raise
            if state.get("paused"):
                # An operator action, not the payer's: wait and retry, do not
                # consume the occurrence.
                return defer("DESK_PAUSED", "desk is paused; nothing was built")
            # Inventory is deliberately not pre-checked: a desk may sync its
            # balances lazily on quote, so an idle state can legitimately read 0.
            # The quote is the authority and returns DESK_INVENTORY if short.

        # ---- 4. quote ------------------------------------------------------
        try:
            quote: QuoteView = self.backend.create_quote(
                payee_id=schedule.payee_id,
                amount_in_usdc=schedule.amount_in_usdc,
                payer=schedule.payer,
            )
        except BackendError as exc:
            if exc.retryable:
                return defer(exc.code, exc.message)
            raise

        if quote.is_expired(now):
            return defer("QUOTE_EXPIRED", f"quote {quote.id} expired before it was used")
        if rule.min_rate_micro and quote.rate_micro < rule.min_rate_micro:
            return hold(
                "RATE_TOO_LOW",
                f"desk rate {quote.rate_micro} micro-NGN/USD is below the payer's "
                f"minimum {rule.min_rate_micro}",
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
                amount_out_cngn=quote.amount_out_cngn,
            )
        if quote.min_out_cngn and quote.amount_out_cngn < quote.min_out_cngn:
            return hold(
                "RATE_TOO_LOW",
                "quoted output is below the quote's min_out",
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
                amount_out_cngn=quote.amount_out_cngn,
            )

        # ---- 5. build / submit --------------------------------------------
        threshold = rule.approval_threshold_usdc
        over_threshold = bool(threshold) and schedule.amount_in_usdc > threshold
        auto = (
            schedule.auto_submit
            and self.settings.auto_submit
            and not over_threshold
        )
        needs_approval = schedule.auto_submit and (over_threshold or not self.settings.auto_submit)

        if not claim:
            self._emit(
                "schedule.planned",
                severity="info",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason="DRY_RUN",
                data={
                    "quote_id": quote.id,
                    "rate_micro": quote.rate_micro,
                    "amount_in_usdc": schedule.amount_in_usdc,
                    "auto_submit": auto,
                },
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="planned",
                reason="DRY_RUN",
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
                amount_out_cngn=quote.amount_out_cngn,
            )

        if auto:
            auto_submit_attempted = True
        try:
            payout: PayoutView = self.backend.create_payout(
                quote.id, auto_submit=auto, payer=schedule.payer
            )
        except BackendError as exc:
            if not auto_submit_attempted and exc.retryable:
                return defer(exc.code, exc.message)
            # A submit may have raced the error. Do not retry; make it visible.
            self.state.finish_run(
                schedule.id,
                due_at,
                state="uncertain",
                outcome="uncertain",
                reason=exc.code,
            )
            self.state.advance_schedule(
                schedule.id, due_at=due_at, outcome="uncertain", now=now
            )
            self._emit(
                "payout.unknown",
                severity="critical",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason=exc.code,
                detail=(
                    f"{exc.message}. The worker will not retry this occurrence; "
                    "check the chain before acting."
                ),
                data={"quote_id": quote.id, "auto_submit": auto},
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="uncertain",
                reason=exc.code,
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
            )
        except Exception as exc:  # noqa: BLE001 - unknown outcome, fail closed
            self.state.finish_run(
                schedule.id,
                due_at,
                state="uncertain",
                outcome="uncertain",
                reason="UNEXPECTED_ERROR",
            )
            self.state.advance_schedule(
                schedule.id, due_at=due_at, outcome="uncertain", now=now
            )
            self._emit(
                "payout.unknown",
                severity="critical",
                payer=schedule.payer,
                schedule_id=schedule.id,
                reason="UNEXPECTED_ERROR",
                detail=f"{type(exc).__name__}: {exc}",
                data={"quote_id": quote.id, "auto_submit": auto},
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="uncertain",
                reason="UNEXPECTED_ERROR",
                quote_id=quote.id,
            )

        status = (payout.status or "quoted").lower()
        terminal_unknown = status == "unknown"

        if terminal_unknown:
            self.state.finish_run(
                schedule.id,
                due_at,
                state="uncertain",
                outcome="unknown",
                payout_id=payout.id,
                reason="UNKNOWN_OUTCOME",
            )
            self.state.advance_schedule(
                schedule.id,
                due_at=due_at,
                outcome="unknown",
                payout_id=payout.id,
                now=now,
            )
            self.state.mark_unknown_notified(payout.id)
            self._emit(
                "payout.unknown",
                severity="critical",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                reason="UNKNOWN_OUTCOME",
                detail="payout outcome is unknown; it will never be retried automatically",
                data={"quote_id": quote.id, "status": status},
            )
            return Outcome(
                schedule_id=schedule.id,
                due_at=due_at,
                action="uncertain",
                reason="UNKNOWN_OUTCOME",
                payout_id=payout.id,
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
                amount_out_cngn=quote.amount_out_cngn,
            )

        self.state.finish_run(
            schedule.id,
            due_at,
            state="done",
            outcome=status,
            payout_id=payout.id,
            reason=payout.error_code,
        )
        self.state.advance_schedule(
            schedule.id,
            due_at=due_at,
            outcome=status,
            payout_id=payout.id,
            now=now,
        )

        if status in {"settled", "submitted", "signed"}:
            action = "submitted"
            self._emit(
                "payout.submitted",
                severity="info",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                detail=f"payout {status}",
                data={
                    "quote_id": quote.id,
                    "status": status,
                    "txid": payout.txid,
                    "receipt_id": payout.receipt_id,
                    "rate_micro": quote.rate_micro,
                    "amount_in_usdc": schedule.amount_in_usdc,
                    "amount_out_cngn": quote.amount_out_cngn,
                },
            )
        elif status in {"built", "quoted"}:
            action = "built"
            self._emit(
                "payout.approval_required" if needs_approval else "payout.built",
                severity="info",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                reason="APPROVAL_THRESHOLD" if needs_approval else None,
                detail=(
                    "payout is above the approval threshold and awaits confirmation"
                    if needs_approval
                    else "payout built and awaits a signature"
                ),
                data={
                    "quote_id": quote.id,
                    "amount_in_usdc": schedule.amount_in_usdc,
                    "rate_micro": quote.rate_micro,
                },
            )
        elif status == "failed":
            action = "error"
            self._emit(
                "payout.failed",
                severity="warning",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                reason=payout.error_code or "PAYOUT_FAILED",
                detail="desk/chain reported a failed payout; nothing was retried",
            )
        elif status == "held":
            action = "held"
            self._record_hold(
                schedule,
                due_at,
                payout.error_code or "HELD",
                "API returned a held payout",
                claim=True,
                payout_id=payout.id,
                quote_id=quote.id,
                rate_micro=quote.rate_micro,
            )
            self._emit(
                "payout.held",
                severity="warning",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                reason=payout.error_code or "HELD",
            )
        else:
            action = "built"
            self._emit(
                "payout.built",
                severity="info",
                payer=schedule.payer,
                schedule_id=schedule.id,
                payout_id=payout.id,
                detail=f"payout status {status}",
            )

        return Outcome(
            schedule_id=schedule.id,
            due_at=due_at,
            action=action,
            reason=payout.error_code,
            payout_id=payout.id,
            quote_id=quote.id,
            rate_micro=quote.rate_micro,
            amount_out_cngn=quote.amount_out_cngn,
        )

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _desk_state(fn: Any, payer: str | None) -> dict[str, Any]:
        """Call the desk port with a payer when it accepts one."""
        if payer:
            try:
                return fn(payer=payer) or {}
            except TypeError:
                pass
        return fn() or {}

    def _rules_for(
        self, payer: str, cache: dict[str, list[RuleView]] | None
    ) -> list[RuleView]:
        if cache is not None and payer in cache:
            return cache[payer]
        rules = self.backend.list_rules(payer) or []
        if cache is not None:
            cache[payer] = rules
        return rules

    @staticmethod
    def _select_rule(rules: Sequence[RuleView]) -> RuleView | None:
        if not rules:
            return None
        return max(rules, key=lambda rule: (rule.version, rule.id))

    def _record_hold(
        self,
        schedule: Schedule,
        due_at: str | None,
        reason: str,
        detail: str | None,
        *,
        claim: bool,
        **extra: Any,
    ) -> None:
        if not claim:
            return
        self.state.record_hold(
            {
                "schedule_id": schedule.id,
                "due_at": due_at,
                "payer": schedule.payer,
                "payee_id": schedule.payee_id,
                "amount_in_usdc": schedule.amount_in_usdc,
                "reason": reason,
                "detail": detail,
                **{k: v for k, v in extra.items() if v is not None},
            }
        )

    # ---------------------------------------------------------------- unknowns
    def reconcile_unknown(self, now: datetime | None = None) -> int:
        """Notify about ``unknown`` payouts exactly once. Never submit them."""
        now = now or self.clock()
        payers = {schedule.payer for schedule in self.state.list_schedules()}
        if not payers:
            return 0
        reviewed = 0
        for payer in sorted(payers):
            try:
                payouts = self.backend.list_payouts(payer, statuses=["unknown"])
            except BackendError as exc:
                self._emit(
                    "worker.error",
                    severity="warning",
                    payer=payer,
                    reason=exc.code,
                    detail=f"cannot list unknown payouts: {exc.message}",
                )
                continue
            for payout in payouts:
                reviewed += 1
                if not self.settings.notify_unknown:
                    continue
                if not self.state.mark_unknown_notified(payout.id):
                    continue
                self._emit(
                    "payout.unknown",
                    severity="critical",
                    payer=payer,
                    payout_id=payout.id,
                    reason="UNKNOWN_OUTCOME",
                    detail=(
                        "outcome unknown; the worker did not retry it. Confirm the "
                        "txid on chain before acting."
                    ),
                    data={
                        "txid": payout.txid,
                        "quote_id": payout.quote_id,
                        "amount_in_usdc": payout.amount_in_usdc,
                    },
                )
        return reviewed

    # ---------------------------------------------------------------- one pass
    def run_once(self, *, reconcile: bool = True) -> RunSummary:
        started = self.clock()
        summary = RunSummary(started_at=iso(started))
        self._notifications = 0
        try:
            summary.refresh = self.refresh_quotes()
        except Exception as exc:  # noqa: BLE001
            summary.errors.append(f"refresh_quotes: {type(exc).__name__}: {exc}")
            log.warning("refresh_quotes failed", exc_info=True)

        try:
            due = self.state.due_schedules(started)
            summary.due = len(due)
            summary.outcomes.extend(self.run_due_rules(started))
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            summary.errors.append(f"run_due_rules: {type(exc).__name__}: {exc}")
            log.warning("run_due_rules failed", exc_info=True)
            self._emit(
                "worker.error",
                severity="critical",
                reason="RUNNER_ERROR",
                detail=f"{type(exc).__name__}: {exc}",
            )

        if reconcile:
            try:
                summary.unknown_reviewed = self.reconcile_unknown(started)
            except Exception as exc:  # noqa: BLE001
                summary.errors.append(f"reconcile_unknown: {type(exc).__name__}: {exc}")
                log.warning("reconcile_unknown failed", exc_info=True)

        summary.notifications = self._notifications
        summary.finished_at = iso(self.clock())
        return summary
