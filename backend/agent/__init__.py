"""NairaRail autonomous payout agent (B13).

The agent is a thin decision layer over the desk and the vault guard. It never
holds a wallet, never names a destination and never signs: it asks an
OpenAI-compatible model to choose one tool from a closed set, checks the choice
against the payer's signed rule, and then either pays through the vault-mode
desk or records a hold.

Public entry points::

    from backend.agent.loop import run_once

CLI::

    python -m backend.agent --once --payer <wallet> --payee <id> --amount-usdc 0.1
    python -m backend.agent --due
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
