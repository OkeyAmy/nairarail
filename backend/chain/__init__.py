"""NairaRail chain adapter (B2).

The Node service in ``chaind.mjs`` owns the desk key and speaks JSON on
``NR_CHAIN_PORT``. :class:`ChainClient` is the typed Python face of it.
"""

from .client import (
    CODE_CHAIN_ERROR,
    CODE_DESK_INVENTORY,
    CODE_INSUFFICIENT_USDC,
    CODE_NOT_FOUND,
    CODE_SIGNING_REFUSED,
    CODE_SIMULATION_FAILED,
    CODE_UNKNOWN_OUTCOME,
    CODE_VALIDATION,
    CODE_VAULT_NOT_CONFIGURED,
    ChainClient,
    ChainError,
    ChainResponseError,
    ChainTransportError,
)

__all__ = [
    "CODE_CHAIN_ERROR",
    "CODE_DESK_INVENTORY",
    "CODE_INSUFFICIENT_USDC",
    "CODE_NOT_FOUND",
    "CODE_SIGNING_REFUSED",
    "CODE_SIMULATION_FAILED",
    "CODE_UNKNOWN_OUTCOME",
    "CODE_VALIDATION",
    "CODE_VAULT_NOT_CONFIGURED",
    "ChainClient",
    "ChainError",
    "ChainResponseError",
    "ChainTransportError",
]
