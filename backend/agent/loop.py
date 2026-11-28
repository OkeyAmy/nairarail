"""One-shot autonomous payout loop.

``run_once`` is deliberately small and boring:

1. load the payer's rule, payees and rate;
2. build a compact fact sheet and ask the model for exactly one tool call;
3. reject any tool outside the closed set, validate its arguments;
4. let ``pay_vault`` quote, run :mod:`backend.agent.policy`, build in vault mode
   and submit;
5. journal one line, whatever happened.

Failure discipline:

* no model, no key, a plain-text answer or an invalid tool -> **hold**, typed;
* a policy refusal -> **hold**, no build and no submit;
* ``UNKNOWN_OUTCOME`` -> **unknown**, never retried (not in this run and not for
  the same payee/amount on a later run);
* at most one payout action per run, enforced twice (single tool call and a
  ``paid_this_run`` guard in the tool).

``due=True`` reads the worker's own state file and processes at most one due
schedule. It claims the occurrence before any money can move.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping

from ..config import Config
from ..core.store import Store
from ..core.timeutil import iso_seconds_ago
from ..desk.service import DeskConfig, DeskError, DeskService
from ..worker.state import StateError, WorkerState, load_state
from . import journal as agent_journal
from . import policy, tools
from .llm import (
    CODE_MODEL_NOT_CONFIGURED,
    LLMClient,
    LLMError,
)
from .tools import ToolContext, ToolError

WEEK_SECONDS = 7 * 86_400
SCHEMA_VERSION = 1

REASON_PAYER_REQUIRED = "PAYER_REQUIRED"
REASON_AMOUNT_REQUIRED = "AMOUNT_REQUIRED"
REASON_AMOUNT_INVALID = "AMOUNT_INVALID"
REASON_NO_DUE_SCHEDULE = "NO_DUE_SCHEDULE"
REASON_ALREADY_PROCESSED = "ALREADY_PROCESSED"
REASON_STORE_UNAVAILABLE = "STORE_UNAVAILABLE"
REASON_UNEXPECTED_ERROR = "UNEXPECTED_ERROR"
REASON_UNKNOWN_OUTCOME = tools.CODE_UNKNOWN_OUTCOME


@dataclass
class RunResult:
    ok: bool
    action: str
    reason: str
    payer: str | None = None
    payee_id: str | None = None
    amount_in_usdc: int | None = None
    tool: str | None = None
    txid: str | None = None
    quote: Mapping[str, Any] | None = None
    model: str | None = None
    detail: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    journal_path: str | None = None
    journal_error: str | None = None
    run_id: str = ""
    schedule_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "action": self.action,
            "reason": self.reason,
            "payer": self.payer,
            "payee_id": self.payee_id,
            "amount_in_usdc": self.amount_in_usdc,
            "tool": self.tool,
            "txid": self.txid,
            "model": self.model,
            "detail": self.detail,
            "data": dict(self.data),
            "run_id": self.run_id,
            "journal_path": self.journal_path,
            "schedule_id": self.schedule_id,
        }
        if self.quote is not None:
            out["quote"] = tools._compact_quote(self.quote)
        if self.journal_error:
            out["journal_error"] = self.journal_error
        return out


# --------------------------------------------------------------------- setup
def _config(config: Config | None) -> Config:
    return config if config is not None else Config.from_env()


def _vault_desk(config: Config) -> DeskService:
    """A DeskService whose default mode is vault. Mode is also passed per call."""
    cfg = DeskConfig.from_config(config)
    cfg = replace(cfg, agent_mode="vault")
    return DeskService(config=cfg)


def _store(config: Config, store: Store | None) -> tuple[Store, bool]:
    if store is not None:
        return store, False
    return Store(config.db), True


def _api_url(config: Config) -> str:
    raw = os.environ.get("NR_API_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    return f"http://{config.api_host}:{config.api_port}"


def _now_epoch(now: int | float | None) -> int:
    if now is None:
        return int(datetime.now(timezone.utc).timestamp())
    return int(now)


def _coerce_amount(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ToolError(REASON_AMOUNT_INVALID, "amount must not be a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        raise ToolError(REASON_AMOUNT_INVALID, "amount must not be a float")
    if isinstance(value, str):
        return tools.parse_amount_usdc(value)
    raise ToolError(REASON_AMOUNT_INVALID, "amount must be an integer or decimal string")


def _now_dt(now: int) -> datetime:
    return datetime.fromtimestamp(int(now), tz=timezone.utc)


# ------------------------------------------------------------------- due mode
def pick_due_schedule(
    state: WorkerState,
    *,
    payer: str | None = None,
    now: int | None = None,
) -> Any | None:
    """At most one due schedule, optionally limited to one payer."""
    clock = _now_dt(_now_epoch(now))
    due = state.due_schedules(clock)
    if payer:
        due = [schedule for schedule in due if schedule.payer == payer]
    return due[0] if due else None


# --------------------------------------------------------------------- facts
def _rule_facts(rule: Any, config: Config) -> dict[str, Any] | None:
    if rule is None:
        return None
    return {
        "id": policy.get_field(rule, "id"),
        "version": policy.get_field(rule, "version"),
        "active": bool(policy.get_field(rule, "active", True)),
        "per_payout_cap_usdc": policy.get_field(rule, "per_payout_cap_usdc"),
        "weekly_cap_usdc": policy.get_field(rule, "weekly_cap_usdc"),
        "min_rate_micro": policy.get_field(rule, "min_rate_micro"),
        "approval_threshold_usdc": policy.get_field(rule, "approval_threshold_usdc"),
        "payee_allowlist": list(policy.get_field(rule, "payee_allowlist", []) or []),
        "expires_at": policy.get_field(rule, "expires_at"),
        "effective_per_payout_cap_usdc": policy.effective_per_payout_cap(rule, config),
        "effective_weekly_cap_usdc": policy.effective_weekly_cap(rule, config),
    }


def _payee_facts(store: Store, payer: str, limit: int = 50) -> list[dict[str, Any]]:
    payees = store.payees.list(payer)
    return [
        {
            "id": payee.id,
            "name": payee.name,
            "wallet": payee.wallet,
            "allowlisted": bool(payee.allowlisted),
        }
        for payee in payees[:limit]
    ]


def _safe_rate(provider) -> tuple[dict[str, Any] | None, str | None]:
    if provider is None:
        return None, "no rate provider"
    try:
        rate = dict(provider() or {})
    except ToolError as exc:
        return None, exc.code
    except Exception as exc:  # noqa: BLE001 - prompt only; policy uses the quote
        return None, type(exc).__name__
    if int(rate.get("rate_micro") or 0) <= 0:
        return None, policy.REASON_RATE_UNAVAILABLE
    return rate, None


def _spent_week(store: Store, payer: str) -> int:
    return int(
        store.payouts.weekly_spend(payer, since_iso=iso_seconds_ago(WEEK_SECONDS))
    )


def _unknown_pending(store: Store, payer: str, payee_id: str, amount: int) -> bool:
    try:
        payouts = store.payouts.list(payer, status="unknown", limit=200)
    except Exception:  # noqa: BLE001 - fail closed
        return True
    return policy.has_unresolved_unknown(
        payouts, payee_id=payee_id, amount_in_usdc=amount
    )


SYSTEM_PROMPT = (
    "You are NairaRail's autonomous payout agent. You pay one saved payee in "
    "naira from a mandate USDC vault.\n"
    "You must choose exactly one of two actions and stop:\n"
    "1. pay_vault — pay the payee and amount in the facts.\n"
    "2. hold — do not pay; record why.\n"
    "Both actions take only a short reason string. The facts already contain "
    "the payer, payee, amount, current rate, rule caps, allowlist, approval "
    "threshold and expiry.\n"
    "Hard rules:\n"
    "- The recipient is fixed to the stored payee in the facts. You cannot name "
    "or change a destination.\n"
    "- The amount is fixed by the facts. You cannot change it.\n"
    "- Choose pay_vault only if the rule is active and unexpired, the payee is "
    "allowlisted, the amount is within the per-payout and weekly caps, the rate "
    "meets the minimum, and the approval threshold is 0 (meaning no approval is "
    "required) or the amount is at or below that threshold.\n"
    "- Otherwise choose hold with a short reason code (for example "
    "APPROVAL_REQUIRED, RATE_TOO_LOW, OVER_CAP, PAYEE_NOT_ALLOWED).\n"
    "- If anything is missing or uncertain, choose hold.\n"
    "- The on-chain guard is the final authority; your choice is a pre-check.\n"
    "Call exactly one of: pay_vault, hold."
)


def _facts_text(facts: Mapping[str, Any]) -> str:
    """A compact key/value sheet. A large facts JSON made Gemini reject the
    function call as MALFORMED_FUNCTION_CALL; this keeps the decision surface
    small and unambiguous."""
    payee = facts.get("payee") or {}
    rule = facts.get("rule") or {}
    rate = facts.get("rate") or {}
    rate_micro = int(rate.get("rate_micro") or 0)
    rate_out = int(rate.get("rate_out_micro") or rate_micro)
    per_cap = int(rule.get("effective_per_payout_cap_usdc") or 0)
    week_cap = int(rule.get("effective_weekly_cap_usdc") or 0)
    min_rate = int(rule.get("min_rate_micro") or 0)
    spent = int(facts.get("weekly_spent_usdc") or 0)
    lines = [
        "Decide the next action for this payout.",
        f"Payer: {facts.get('payer')}",
        f"Payee: {payee.get('name')} ({payee.get('id')}), wallet {payee.get('wallet')}",
        f"Payee allowlisted: {'yes' if payee.get('allowlisted') else 'no'}",
        f"Amount: {facts.get('amount_usdc')} USDC ({facts.get('amount_in_usdc')} base units)",
        f"Rate: {rate_micro / 1e6:.6f} NGN/USD (payer rate {rate_out / 1e6:.6f}, source {rate.get('source')}, stale {bool(rate.get('stale'))})",
        f"Rule: per payout {per_cap / 1e6:.6f} USDC, weekly {week_cap / 1e6:.6f} USDC, spent this week {spent / 1e6:.6f} USDC",
        f"Minimum rate: {min_rate / 1e6:.6f} NGN/USD; approval threshold {int(rule.get('approval_threshold_usdc') or 0) / 1e6:.6f} USDC",
        f"Rule active: {'yes' if rule.get('active') else 'no'}; expires at {rule.get('expires_at')}",
        "Allowed actions: pay_vault, hold",
    ]
    return "\n".join(lines)


def build_messages(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _facts_text(facts)},
    ]


# ------------------------------------------------------------------ journal
def _journal_entry(result: RunResult, *, model_provider: str | None = None) -> dict[str, Any]:
    entry = {
        "v": SCHEMA_VERSION,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": result.run_id,
        "payer": result.payer,
        "payee_id": result.payee_id,
        "amount_in_usdc": result.amount_in_usdc,
        "mode": "vault",
        "tool": result.tool,
        "action": result.action,
        "ok": result.ok,
        "reason": result.reason,
        "detail": result.detail,
        "txid": result.txid,
        "model": result.model,
        "model_provider": model_provider,
        "schedule_id": result.schedule_id,
        "data": result.data,
    }
    if result.quote is not None:
        entry["quote"] = tools._compact_quote(result.quote)
    return entry


def _write_journal(
    result: RunResult,
    *,
    path: str | None,
    model_provider: str | None,
) -> None:
    try:
        result.journal_path = agent_journal.append(
            _journal_entry(result, model_provider=model_provider), path=path
        )
    except Exception as exc:  # noqa: BLE001 - a journal failure must not retry money
        result.journal_error = f"{type(exc).__name__}: {exc}"


def _finish_due(
    state: WorkerState,
    schedule: Any,
    result: RunResult,
    *,
    now: int,
) -> None:
    """Close the claimed occurrence. Never leave it ``started``."""
    try:
        if result.action == "paid":
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="done",
                outcome="settled",
                payout_id=result.data.get("payout_id"),
                reason=result.reason,
            )
            state.advance_schedule(
                schedule.id,
                due_at=schedule.due_at,
                outcome="settled",
                now=_now_dt(now),
            )
        elif result.action == "unknown":
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="uncertain",
                outcome="unknown",
                reason=result.reason,
            )
            state.advance_schedule(
                schedule.id,
                due_at=schedule.due_at,
                outcome="unknown",
                now=_now_dt(now),
            )
        elif result.action == "held":
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="done",
                outcome="held",
                reason=result.reason,
            )
            state.advance_schedule(
                schedule.id,
                due_at=schedule.due_at,
                outcome="held",
                now=_now_dt(now),
            )
        elif result.reason in {CODE_MODEL_NOT_CONFIGURED, "MODEL_ERROR"}:
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="deferred",
                outcome="deferred",
                reason=result.reason,
            )
            state.defer_schedule(schedule.id, seconds=300, now=_now_dt(now))
        elif result.action in {"observed", "quoted"}:
            # The model only read state. Nothing moved; keep the occurrence for
            # a later pass instead of consuming the scheduled payment.
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="deferred",
                outcome="deferred",
                reason=result.action,
            )
            state.defer_schedule(schedule.id, seconds=300, now=_now_dt(now))
        elif result.action == "error":
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="uncertain",
                outcome="uncertain",
                reason=result.reason,
            )
            state.advance_schedule(
                schedule.id,
                due_at=schedule.due_at,
                outcome="uncertain",
                now=_now_dt(now),
            )
        else:
            # A read-only observation or an unexpected failure: keep the
            # occurrence claim closed but let the operator inspect it.
            state.finish_run(
                schedule.id,
                schedule.due_at,
                state="done",
                outcome=result.action,
                reason=result.reason,
            )
            state.advance_schedule(
                schedule.id,
                due_at=schedule.due_at,
                outcome=result.action,
                now=_now_dt(now),
            )
    except (StateError, OSError, KeyError, ValueError):
        # The journal already has the decision; worker state is the worker's
        # concern. Never retry money because bookkeeping failed.
        pass


# ---------------------------------------------------------------------- main
def run_once(
    payer: str | None = None,
    payee_id: str | None = None,
    amount_in_usdc: int | str | None = None,
    due: bool = False,
    *,
    store: Store | None = None,
    desk: DeskService | None = None,
    llm: LLMClient | None = None,
    config: Config | None = None,
    rate_provider=None,
    journal_path: str | None = None,
    worker_state: WorkerState | None = None,
    now: int | float | None = None,
) -> RunResult:
    """Decide and (maybe) execute exactly one payout action."""
    cfg = _config(config)
    owns_store = False
    schedule = None
    state: WorkerState | None = None
    claimed = False
    clock = _now_epoch(now)
    run_id = uuid.uuid4().hex[:16]
    model_provider = getattr(getattr(llm, "config", None), "provider", None)
    amount: int | None = None

    def result(
        ok: bool,
        action: str,
        reason: str,
        *,
        detail: str | None = None,
        tool: str | None = None,
        txid: str | None = None,
        quote: Mapping[str, Any] | None = None,
        model: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> RunResult:
        return RunResult(
            ok=ok,
            action=action,
            reason=reason,
            payer=payer,
            payee_id=payee_id,
            amount_in_usdc=amount if isinstance(amount, int) else None,
            tool=tool,
            txid=txid,
            quote=quote,
            model=model,
            detail=detail,
            data=dict(data or {}),
            run_id=run_id,
            schedule_id=getattr(schedule, "id", None),
        )

    def finish(out: RunResult) -> RunResult:
        _write_journal(out, path=journal_path, model_provider=model_provider)
        if schedule is not None and state is not None and claimed:
            _finish_due(state, schedule, out, now=clock)
        return out

    # ---- due mode -------------------------------------------------------
    if due:
        try:
            state = worker_state or load_state()
            schedule = pick_due_schedule(state, payer=payer, now=clock)
        except (StateError, OSError) as exc:
            return finish(
                result(
                    False,
                    "held",
                    "WORKER_STATE_UNAVAILABLE",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
        if schedule is None:
            return finish(
                result(
                    False,
                    "held",
                    REASON_NO_DUE_SCHEDULE,
                    detail="no schedule is due",
                )
            )
        payer = schedule.payer
        payee_id = schedule.payee_id
        amount = int(schedule.amount_in_usdc)
        try:
            claimed = state.begin_run(schedule.id, schedule.due_at)
        except (StateError, OSError) as exc:
            return finish(
                result(
                    False,
                    "held",
                    "WORKER_STATE_UNAVAILABLE",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
        if not claimed:
            return finish(
                result(
                    False,
                    "held",
                    REASON_ALREADY_PROCESSED,
                    detail="this occurrence was already claimed or processed",
                )
            )

    if not payer:
        return finish(
            result(False, "held", REASON_PAYER_REQUIRED, detail="--payer is required")
        )

    explicit_amount: int | None = None
    try:
        explicit_amount = _coerce_amount(amount_in_usdc)
    except ToolError as exc:
        return finish(result(False, "held", exc.code, detail=exc.message))
    if amount is None:
        amount = explicit_amount
    elif explicit_amount is not None and explicit_amount != amount:
        return finish(
            result(
                False,
                "held",
                tools.CODE_AMOUNT_MISMATCH,
                detail="explicit amount does not match the due schedule",
            )
        )
    if amount is None:
        return finish(
            result(
                False,
                "held",
                REASON_AMOUNT_REQUIRED,
                detail="an amount is required (use --amount-usdc or --due)",
            )
        )
    if amount <= 0:
        return finish(
            result(False, "held", REASON_AMOUNT_INVALID, detail="amount must be > 0")
        )

    try:
        store, owns_store = _store(cfg, store)
    except Exception as exc:  # noqa: BLE001
        return finish(
            result(
                False,
                "held",
                REASON_STORE_UNAVAILABLE,
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    if desk is None:
        try:
            desk = _vault_desk(cfg)
        except Exception as exc:  # noqa: BLE001 - config failure must be a hold
            return finish(
                result(
                    False,
                    "held",
                    "DESK_UNAVAILABLE",
                    detail=f"cannot initialise the vault desk: {type(exc).__name__}",
                )
            )
    if rate_provider is None:
        rate_provider = tools.make_rate_provider(desk, _api_url(cfg))

    facts: dict[str, Any] = {
        "payer": payer,
        "payee_id": payee_id,
        "payee": None,
        "amount_in_usdc": amount,
        "amount_usdc": tools.format_amount_usdc(amount),
        "rate": None,
        "rule": None,
        "rule_caps": {},
        "payee_allowlist": [],
        "approval_threshold_usdc": 0,
        "rule_expires_at": None,
        "allowed_actions": ["pay_vault", "hold"],
        "mode": "vault",
        "payer_signature_required": False,
    }

    try:
        rule = store.rules.latest(payer)
    except Exception as exc:  # noqa: BLE001
        return finish(
            result(
                False,
                "held",
                REASON_STORE_UNAVAILABLE,
                detail=f"cannot read rules: {type(exc).__name__}",
            )
        )
    if rule is None:
        return finish(
            result(False, "held", policy.REASON_RULE_MISSING, detail="payer has no active rule")
        )
    facts["rule"] = _rule_facts(rule, cfg)
    facts["rule_caps"] = {
        "per_payout_cap_usdc": facts["rule"].get("effective_per_payout_cap_usdc"),
        "weekly_cap_usdc": facts["rule"].get("effective_weekly_cap_usdc"),
        "min_rate_micro": facts["rule"].get("min_rate_micro"),
    }
    facts["payee_allowlist"] = list(facts["rule"].get("payee_allowlist") or [])
    facts["approval_threshold_usdc"] = facts["rule"].get("approval_threshold_usdc")
    facts["rule_expires_at"] = facts["rule"].get("expires_at")

    if payee_id:
        try:
            payee = store.payees.get_for_payer(str(payee_id), payer)
        except Exception as exc:  # noqa: BLE001
            return finish(
                result(
                    False,
                    "held",
                    REASON_STORE_UNAVAILABLE,
                    detail=f"cannot read payees: {type(exc).__name__}",
                )
            )
        if payee is None:
            return finish(
                result(
                    False,
                    "held",
                    policy.REASON_PAYEE_MISSING,
                    detail=f"payee {payee_id!r} not found for this payer",
                )
            )
        facts["payee"] = {
            "id": payee.id,
            "name": payee.name,
            "wallet": payee.wallet,
            "allowlisted": bool(payee.allowlisted),
        }

    try:
        facts["payees"] = _payee_facts(store, payer)
        facts["weekly_spent_usdc"] = _spent_week(store, payer)
    except Exception as exc:  # noqa: BLE001
        return finish(
            result(
                False,
                "held",
                REASON_STORE_UNAVAILABLE,
                detail=f"cannot read the ledger: {type(exc).__name__}",
            )
        )

    rate, rate_error = _safe_rate(rate_provider)
    facts["rate"] = rate
    if rate_error:
        facts["rate_error"] = rate_error

    if payee_id and _unknown_pending(store, payer, str(payee_id), amount):
        return finish(
            result(
                False,
                "held",
                policy.REASON_UNKNOWN_PENDING,
                detail=(
                    "a previous payout for this payee and amount has an unknown "
                    "outcome; it is never retried automatically"
                ),
            )
        )

    # ---- model ----------------------------------------------------------
    client = llm or LLMClient()
    model_provider = getattr(getattr(client, "config", None), "provider", None)
    messages = build_messages(facts)
    try:
        call = client.complete(messages, tools.DECISION_TOOL_SPECS)
    except LLMError as exc:
        return finish(
            result(
                False,
                "held",
                exc.code,
                detail=exc.message,
                data={"llm_detail": exc.detail} if exc.detail else {},
            )
        )

    model = call.model or getattr(getattr(client, "config", None), "model", None)
    if call.name not in tools.DECISION_TOOL_NAMES:
        return finish(
            result(
                False,
                "held",
                tools.CODE_TOOL_NOT_ALLOWED,
                detail=f"model chose tool {call.name!r}; only pay_vault and hold are allowed",
                tool=call.name,
                model=model,
                data={"arguments": call.arguments},
            )
        )

    # ---- execute one tool ----------------------------------------------
    ctx = ToolContext(
        payer=payer,
        store=store,
        desk=desk,
        config=cfg,
        payee_id=payee_id,
        amount_in_usdc=amount,
        rate_provider=rate_provider,
        now=clock,
        model=model or "",
    )
    try:
        tool_result = tools.execute_decision(ctx, call.name, call.arguments)
    except ToolError as exc:
        return finish(
            result(
                False,
                "held",
                exc.code,
                detail=exc.message,
                tool=call.name,
                model=model,
                data={"arguments": call.arguments, **({"extra": exc.detail} if exc.detail else {})},
            )
        )
    except Exception as exc:  # noqa: BLE001 - fail closed, never retry
        return finish(
            result(
                False,
                "error",
                REASON_UNEXPECTED_ERROR,
                detail=f"{type(exc).__name__}: {exc}",
                tool=call.name,
                model=model,
                data={"arguments": call.arguments},
            )
        )

    action = tool_result.action
    ok = action in {"paid", "observed", "quoted"}
    data = dict(tool_result.data)
    if ctx.notes:
        data["notes"] = list(ctx.notes)
    if tool_result.quote is not None:
        data.setdefault("quote", tools._compact_quote(tool_result.quote))
    if tool_result.code and tool_result.code not in {"OK"}:
        data.setdefault("code", tool_result.code)

    out = result(
        ok,
        action,
        tool_result.code or "OK",
        detail=tool_result.message,
        tool=call.name,
        txid=tool_result.txid,
        quote=tool_result.quote,
        model=model,
        data=data,
    )
    if owns_store:
        out.data.setdefault("store", cfg.db)
    return finish(out)


__all__ = [
    "REASON_ALREADY_PROCESSED",
    "REASON_AMOUNT_INVALID",
    "REASON_AMOUNT_REQUIRED",
    "REASON_NO_DUE_SCHEDULE",
    "REASON_PAYER_REQUIRED",
    "REASON_STORE_UNAVAILABLE",
    "REASON_UNEXPECTED_ERROR",
    "RunResult",
    "SYSTEM_PROMPT",
    "build_messages",
    "pick_due_schedule",
    "run_once",
]
