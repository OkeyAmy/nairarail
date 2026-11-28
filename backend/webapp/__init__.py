"""NairaRail payer web app: landing page plus a no-build-step SPA.

The orchestrator mounts the app with::

    from backend.webapp import install
    install(app)

``install`` is idempotent and replaces any earlier ``GET /`` route so the
landing page wins over the API's JSON root.
"""

from __future__ import annotations

from .router import install, router

__all__ = ["install", "router"]
