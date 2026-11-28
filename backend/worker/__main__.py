"""CLI: ``python -m backend.worker --once``.

Examples::

    python -m backend.worker --once
    python -m backend.worker --once --dry-run
    python -m backend.worker --interval 60
    python -m backend.worker --add-schedule --payer <wallet> \
        --payee-id <payee_id> --amount-usdc 0.1 --cadence weekly \
        --due-at 2026-11-28T09:00:00Z
    python -m backend.worker --list-schedules

Exit codes: ``0`` success, ``1`` the pass reported errors, ``2`` usage/config,
``3`` the API was unreachable.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __version__
from .models import Schedule, iso, parse_dt, usdc_to_base_units, utcnow
from .notify import Notifier
from .runner import Runner, RunnerSettings
from .scheduler import (
    MIN_INTERVAL,
    LoopResult,
    json_line,
    run_loop,
)
from .state import CADENCES, StateError, WorkerState, default_state_path

log = logging.getLogger("nairarail.worker")

EXIT_OK = 0
EXIT_RUNNER_ERROR = 1
EXIT_USAGE = 2
EXIT_API_UNAVAILABLE = 3


# --------------------------------------------------------------------- env/wallet
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(raw: bytes) -> str:
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = _B58[remainder] + encoded
    pad = 0
    for byte in raw:
        if byte == 0:
            pad += 1
        else:
            break
    return "1" * pad + (encoded or "")


def payer_from_keypair(path: str | os.PathLike[str]) -> str:
    """Derive a Solana address from a keypair JSON (64-byte or 32-byte seed)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):  # tolerate {"secretKey": [...]}
        data = data.get("secretKey") or data.get("keypair") or data.get("key")
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON byte array")
    raw = bytes(int(b) for b in data)
    if len(raw) == 64:
        raw = raw[32:]
    elif len(raw) == 32:
        try:
            from nacl.signing import SigningKey

            raw = SigningKey(raw).verify_key.encode()
        except Exception as exc:  # pragma: no cover - optional dependency
            raise ValueError(f"{path}: cannot derive a public key from a seed") from exc
    elif len(raw) != 32:
        raise ValueError(f"{path}: expected 32 or 64 bytes, got {len(raw)}")
    return b58encode(raw)


def resolve_payer(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    for name in ("NR_WORKER_PAYER", "NR_PAYER"):
        if os.environ.get(name):
            return os.environ[name]
    keypair = os.environ.get("NR_TEST_PAYER_KEYPAIR")
    if keypair and Path(keypair).exists():
        try:
            return payer_from_keypair(keypair)
        except Exception as exc:  # pragma: no cover - bad file is a config issue
            log.warning("cannot derive payer from %s: %s", keypair, exc)
    return None


def parse_when(value: str) -> str:
    """Accept ISO-8601, ``now``, or a relative ``+30m`` / ``+2h`` / ``+1d``."""
    text = (value or "").strip()
    if text.lower() == "now":
        return iso(utcnow())
    if text.startswith("+"):
        unit = text[-1].lower()
        amount = int(text[1:-1])
        factors = {"m": 60, "h": 3600, "d": 86400}
        if unit not in factors:
            raise ValueError(f"unsupported relative time {value!r}; use +Nm, +Nh or +Nd")
        return iso(utcnow() + timedelta(seconds=amount * factors[unit]))
    parsed = parse_dt(text)
    if parsed is None:
        raise ValueError(f"cannot parse --due-at {value!r} (use ISO-8601 or 'now')")
    return iso(parsed)


# ------------------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.worker",
        description="NairaRail schedule worker (build/hold, never blind-retry).",
    )
    parser.add_argument("--version", action="version", version=f"nairarail-worker {__version__}")

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run one pass and exit")
    mode.add_argument(
        "--interval",
        type=float,
        metavar="SEC",
        help="run passes every SEC seconds (min 5)",
    )

    parser.add_argument("--state", default=None, help=f"state file (default {default_state_path()})")
    parser.add_argument("--payer", default=None, help="payer wallet (default from env/keypair)")
    parser.add_argument("--api-url", default=None, help="API base URL")
    parser.add_argument("--chain-url", default=None, help="chain adapter base URL")
    parser.add_argument("--webhook-url", default=None, help="POST events here (NR_WEBHOOK_URL)")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout seconds")

    auto = parser.add_mutually_exclusive_group()
    auto.add_argument(
        "--auto-submit",
        dest="auto_submit",
        action="store_true",
        default=None,
        help="allow schedules flagged auto_submit to submit (dev demo)",
    )
    auto.add_argument(
        "--no-auto-submit", dest="auto_submit", action="store_false", help="build only"
    )
    parser.add_argument(
        "--defer-seconds",
        type=int,
        default=None,
        help="retry delay after a retryable pre-submission failure (default 300)",
    )
    parser.add_argument("--dry-run", action="store_true", help="evaluate, never build")
    parser.add_argument("--no-reconcile", action="store_true", help="skip unknown-payout sweep")
    parser.add_argument("--quiet", action="store_true", help="only emit the final JSON")

    sched = parser.add_argument_group("schedule management")
    sched.add_argument("--add-schedule", action="store_true", help="add or update a schedule")
    sched.add_argument("--remove-schedule", metavar="ID", help="delete a schedule by id")
    sched.add_argument("--list-schedules", action="store_true", help="print schedules as JSON")
    sched.add_argument("--id", default=None, help="schedule id (default auto)")
    sched.add_argument("--payee-id", default=None, help="payee id to pay")
    sched.add_argument("--amount", default=None, help="amount in USDC base units (100000 = 0.1)")
    sched.add_argument("--amount-usdc", default=None, help="amount in USDC (e.g. 0.1)")
    sched.add_argument("--cadence", default="weekly", choices=CADENCES)
    sched.add_argument("--due-at", default=None, help="ISO-8601, 'now', or +30m")
    sched.add_argument("--schedule-auto-submit", action="store_true", help="per-schedule auto submit")
    sched.add_argument("--memo", default=None)
    sched.add_argument("--activate", action="store_true", help="set active=true")
    sched.add_argument("--deactivate", action="store_true", help="set active=false")
    return parser


def _settings_from_args(args: argparse.Namespace) -> RunnerSettings:
    env_settings = RunnerSettings.from_env()
    defer = args.defer_seconds if args.defer_seconds is not None else env_settings.defer_seconds
    auto = args.auto_submit if args.auto_submit is not None else env_settings.auto_submit
    return RunnerSettings(
        auto_submit=bool(auto),
        defer_seconds=max(1, int(defer)),
        dry_run=bool(args.dry_run),
    )


def _amount_base_units(args: argparse.Namespace) -> int:
    if args.amount is not None and args.amount_usdc is not None:
        raise ValueError("use only one of --amount and --amount-usdc")
    if args.amount_usdc is not None:
        return usdc_to_base_units(args.amount_usdc)
    if args.amount is not None:
        return int(args.amount)
    raise ValueError("one of --amount or --amount-usdc is required")


def _emit(payload: dict[str, Any], stream: Any) -> None:
    print(json_line(payload), file=stream, flush=True)


def cmd_add_schedule(
    args: argparse.Namespace, state: WorkerState, payer: str | None, stdout: Any
) -> int:
    payer = payer or resolve_payer(None)
    if not payer:
        raise ValueError("--payer (or NR_TEST_PAYER_KEYPAIR) is required to add a schedule")
    if not args.payee_id:
        raise ValueError("--payee-id is required")
    amount = _amount_base_units(args)
    if amount <= 0:
        raise ValueError("amount must be positive")
    now = utcnow()
    due_at = parse_when(args.due_at) if args.due_at else iso(now)
    schedule_id = args.id or f"sch_{now.strftime('%Y%m%dT%H%M%S')}_{payer[:4]}"

    existing = state.get_schedule(schedule_id)
    schedule = existing or Schedule(
        id=schedule_id,
        payer=payer,
        payee_id=args.payee_id,
        amount_in_usdc=amount,
        created_at=iso(now),
    )
    schedule.payer = payer
    schedule.payee_id = args.payee_id
    schedule.amount_in_usdc = amount
    schedule.cadence = args.cadence
    schedule.due_at = due_at
    if args.memo is not None:
        schedule.memo = args.memo
    if args.schedule_auto_submit:
        schedule.auto_submit = True
    if args.activate:
        schedule.active = True
    if args.deactivate:
        schedule.active = False
    if existing is None:
        schedule.active = not args.deactivate

    with state.locked():
        state.load()
        state.upsert_schedule(schedule)
        state.save()
    _emit({"ok": True, "schedule": schedule.to_dict()}, stdout)
    return EXIT_OK


def cmd_remove_schedule(schedule_id: str, state: WorkerState, stdout: Any) -> int:
    with state.locked():
        state.load()
        removed = state.remove_schedule(schedule_id)
        if removed:
            state.save()
    payload = {"ok": removed, "removed": schedule_id}
    if not removed:
        payload["code"] = "NOT_FOUND"
    _emit(payload, stdout)
    return EXIT_OK if removed else EXIT_RUNNER_ERROR


def cmd_list_schedules(state: WorkerState, stdout: Any) -> int:
    schedules = [s.to_dict() for s in state.list_schedules()]
    _emit({"ok": True, "count": len(schedules), "schedules": schedules}, stdout)
    return EXIT_OK


def _bind_runner(
    args: argparse.Namespace,
    state: WorkerState,
    *,
    backend: Any,
    notifier: Notifier | None = None,
) -> Runner:
    return Runner(
        backend,
        state,
        notifier or Notifier(webhook_url=args.webhook_url),
        settings=_settings_from_args(args),
    )


def _check_api(backend: Any) -> tuple[bool, str | None]:
    health = getattr(backend, "api", backend)
    probe = getattr(health, "health", None)
    if probe is None:
        return True, None
    try:
        payload = probe()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if isinstance(payload, dict) and payload.get("ok") is False:
        return False, str(payload.get("message") or payload)
    return True, None


def main(
    argv: Sequence[str] | None = None,
    *,
    backend_factory: Callable[..., Any] | None = None,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=stderr,
    )

    state = WorkerState(args.state or default_state_path())
    try:
        state.load()
    except StateError as exc:
        _emit({"ok": False, "code": "STATE_ERROR", "message": str(exc)}, stdout)
        return EXIT_RUNNER_ERROR

    payer = resolve_payer(args.payer)

    # ---- management commands do not need the API --------------------------
    try:
        if args.add_schedule:
            return cmd_add_schedule(args, state, payer, stdout)
        if args.remove_schedule:
            return cmd_remove_schedule(args.remove_schedule, state, stdout)
        if args.list_schedules:
            return cmd_list_schedules(state, stdout)
    except (ValueError, StateError) as exc:
        _emit({"ok": False, "code": "USAGE", "message": str(exc)}, stdout)
        return EXIT_USAGE

    if not args.once and args.interval is None:
        parser.print_usage(stderr)
        _emit({"ok": False, "code": "USAGE", "message": "use --once or --interval"}, stdout)
        return EXIT_USAGE

    if args.interval is not None and args.interval < MIN_INTERVAL:
        _emit(
            {
                "ok": False,
                "code": "USAGE",
                "message": f"--interval must be >= {MIN_INTERVAL}s",
            },
            stdout,
        )
        return EXIT_USAGE

    if not payer and not state.list_schedules():
        _emit(
            {
                "ok": False,
                "code": "NO_PAYER",
                "message": "set --payer or NR_TEST_PAYER_KEYPAIR, and add a schedule",
            },
            stdout,
        )
        return EXIT_USAGE

    # ---- wire the backend lazily (B1/B2 are separate agents) --------------
    try:
        if backend_factory is not None:
            backend = backend_factory(payer=payer, args=args)
        else:
            from .api_client import build_backend

            backend = build_backend(
                api_url=args.api_url,
                chain_url=args.chain_url,
                payer=payer,
                timeout=args.timeout,
            )
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "code": "BACKEND_INIT", "message": str(exc)}, stdout)
        return EXIT_API_UNAVAILABLE

    reachable, detail = _check_api(backend)
    if not reachable:
        _emit(
            {
                "ok": False,
                "code": "API_UNAVAILABLE",
                "message": "cannot reach the NairaRail API; start it or pass --api-url",
                "detail": detail,
            },
            stdout,
        )
        return EXIT_API_UNAVAILABLE

    runner = _bind_runner(args, state, backend=backend, notifier=Notifier(webhook_url=args.webhook_url))

    if args.once:
        try:
            with state.locked():
                state.load()
                summary = runner.run_once(reconcile=not args.no_reconcile)
        except StateError as exc:
            _emit({"ok": False, "code": "LOCKED", "message": str(exc)}, stdout)
            return EXIT_RUNNER_ERROR
        _emit(summary.to_dict(), stdout)
        return EXIT_OK if not summary.errors else EXIT_RUNNER_ERROR

    def on_summary(summary: Any, iteration: int) -> None:
        payload = summary.to_dict()
        payload["iteration"] = iteration
        print(json_line(payload), file=stdout, flush=True)

    result: LoopResult = run_loop(
        runner,
        state,
        interval=float(args.interval),
        on_summary=on_summary,
    )
    _emit({"ok": result.ok, "iterations": result.iterations, "stopped": result.stopped}, stdout)
    return EXIT_OK if result.ok else EXIT_RUNNER_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
