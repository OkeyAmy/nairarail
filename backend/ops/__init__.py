"""Operations layer: structured logging, middleware, idempotency and audit.

Nothing in this package imports the API layer. It is safe to use from
``backend.server`` and from tests with a bare FastAPI app.
"""

from .logging import JsonFormatter, configure_logging, get_logger, log_event
from .middleware import OpsMiddleware, OpsSettings, OpsStore, install_ops_middleware

__all__ = [
    "JsonFormatter",
    "OpsMiddleware",
    "OpsSettings",
    "OpsStore",
    "configure_logging",
    "get_logger",
    "install_ops_middleware",
    "log_event",
]
