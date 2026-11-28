"""NairaRail desk (B2): quotes, atomic fills, inventory and P&L."""

from .inventory import Inventory, now_iso
from .service import (
    CODE_CHAIN_ERROR,
    CODE_DESK_INVENTORY,
    CODE_DESK_PAUSED,
    CODE_INSUFFICIENT_USDC,
    CODE_NOT_FOUND,
    CODE_OVER_CAP,
    CODE_QUOTE_EXPIRED,
    CODE_RATE_TOO_LOW,
    CODE_RATE_UNAVAILABLE,
    CODE_SIMULATION_FAILED,
    CODE_UNKNOWN_OUTCOME,
    CODE_VALIDATION,
    CODE_VAULT_NOT_CONFIGURED,
    DeskConfig,
    DeskError,
    DeskService,
)

__all__ = [
    "CODE_CHAIN_ERROR",
    "CODE_DESK_INVENTORY",
    "CODE_DESK_PAUSED",
    "CODE_INSUFFICIENT_USDC",
    "CODE_NOT_FOUND",
    "CODE_OVER_CAP",
    "CODE_QUOTE_EXPIRED",
    "CODE_RATE_TOO_LOW",
    "CODE_RATE_UNAVAILABLE",
    "CODE_SIMULATION_FAILED",
    "CODE_UNKNOWN_OUTCOME",
    "CODE_VALIDATION",
    "CODE_VAULT_NOT_CONFIGURED",
    "DeskConfig",
    "DeskError",
    "DeskService",
    "Inventory",
    "now_iso",
]
