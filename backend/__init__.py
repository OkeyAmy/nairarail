"""NairaRail backend.

The public entry point is :mod:`backend.api.app`; ``uvicorn backend.api.app:app``
serves the HTTP API. Domain, storage, auth and port adapters live in
:mod:`backend.core`.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
