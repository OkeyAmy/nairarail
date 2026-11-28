"""NairaRail worker (B3).

The worker is the part that acts without a human in the loop: it finds due
schedules, asks the desk for a firm quote, builds the payout, holds it when a
payer rule says hold, and notifies. It never retries a payout whose outcome is
``unknown``.

Public entry points::

    from backend.worker.runner import Runner
    from backend.worker.scheduler import run_loop

CLI::

    python -m backend.worker --once
    python -m backend.worker --interval 60
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
