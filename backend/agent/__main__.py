"""CLI for the autonomous payout agent.

Examples::

    python -m backend.agent --once --payer <wallet> --payee <payee_id> \
        --amount-usdc 0.1

    python -m backend.agent --due

    python -m backend.agent --due --payer <wallet>

``--once`` and ``--due`` are mutually exclusive; if neither is given, ``--once``
is assumed. The command prints one JSON object and exits:

* ``0`` — paid, or a read-only observation (quote/rate/rule);
* ``1`` — held, unknown, or an error (no automatic retry happened);
* ``2`` — usage or configuration error.

No key, no seed phrase and no signed transaction is printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from ..config import ConfigError
from ..desk.service import DeskError
from .loop import run_once
from .tools import ToolError, parse_amount_usdc

EXIT_OK = 0
EXIT_HELD = 1
EXIT_USAGE = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.agent",
        description="Decide and optionally execute one NairaRail vault payout.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="process one explicit payout")
    mode.add_argument(
        "--due",
        action="store_true",
        help="process at most one due worker schedule",
    )
    parser.add_argument("--payer", help="payer/owner wallet")
    parser.add_argument("--payee", help="saved payee id")
    parser.add_argument(
        "--amount-usdc",
        help="amount in USDC as a decimal string, e.g. 0.1",
    )
    parser.add_argument("--db", help="override NR_DB (SQLite path)")
    parser.add_argument("--journal", help="override NR_AGENT_JOURNAL")
    parser.add_argument(
        "--now",
        type=int,
        help="override the clock (epoch seconds; for tests/ops only)",
    )
    return parser


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, sort_keys=True, indent=2) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    due = bool(args.due)

    if args.amount_usdc is None and not due:
        parser.error("--amount-usdc is required with --once")
    if args.payee is None and not due:
        parser.error("--payee is required with --once")

    amount: int | None = None
    if args.amount_usdc is not None:
        try:
            amount = parse_amount_usdc(args.amount_usdc)
        except ToolError as exc:
            _emit({"ok": False, "code": exc.code, "message": exc.message})
            return EXIT_USAGE

    import os

    if args.db:
        os.environ["NR_DB"] = args.db
    if args.journal:
        os.environ["NR_AGENT_JOURNAL"] = args.journal

    try:
        result = run_once(
            payer=args.payer,
            payee_id=args.payee,
            amount_in_usdc=amount,
            due=due,
            journal_path=args.journal or None,
            now=args.now,
        )
    except (ConfigError, DeskError, ToolError) as exc:
        code = getattr(exc, "code", type(exc).__name__)
        message = getattr(exc, "message", str(exc))
        _emit({"ok": False, "code": code, "message": message})
        return EXIT_USAGE
    except Exception as exc:  # noqa: BLE001 - CLI boundary, no stack traces
        _emit(
            {
                "ok": False,
                "code": "AGENT_ERROR",
                "message": f"{type(exc).__name__}: {exc}",
            }
        )
        return EXIT_HELD

    _emit(result.to_dict())
    return EXIT_OK if result.ok else EXIT_HELD


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
