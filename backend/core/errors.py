"""Typed errors shared by every layer.

Every client-visible failure is ``{"ok": false, "code": ..., "message": ...,
"detail"?: ...}``. Stack traces never leave the process.
"""

from __future__ import annotations

from typing import Any, Final, Mapping

VALIDATION: Final = "VALIDATION"
AUTH: Final = "AUTH"
NOT_FOUND: Final = "NOT_FOUND"
PAYEE_NOT_ALLOWED: Final = "PAYEE_NOT_ALLOWED"
OVER_CAP: Final = "OVER_CAP"
INSUFFICIENT_USDC: Final = "INSUFFICIENT_USDC"
DESK_INVENTORY: Final = "DESK_INVENTORY"
DESK_PAUSED: Final = "DESK_PAUSED"
QUOTE_EXPIRED: Final = "QUOTE_EXPIRED"
RATE_TOO_LOW: Final = "RATE_TOO_LOW"
CHAIN_ERROR: Final = "CHAIN_ERROR"
CHAIN_UNAVAILABLE: Final = "CHAIN_UNAVAILABLE"
DEV_AUTH_DISABLED: Final = "DEV_AUTH_DISABLED"
RATE_UNAVAILABLE: Final = "RATE_UNAVAILABLE"
REDEMPTION_COMING_SOON: Final = "REDEMPTION_COMING_SOON"
NOT_CONFIGURED: Final = "NOT_CONFIGURED"
RULES_REQUIRED: Final = "RULES_REQUIRED"
SIMULATION_FAILED: Final = "SIMULATION_FAILED"
UNKNOWN_OUTCOME: Final = "UNKNOWN_OUTCOME"

ERROR_CODES: Final[tuple[str, ...]] = (
    VALIDATION,
    AUTH,
    NOT_FOUND,
    PAYEE_NOT_ALLOWED,
    OVER_CAP,
    INSUFFICIENT_USDC,
    DESK_INVENTORY,
    DESK_PAUSED,
    QUOTE_EXPIRED,
    RATE_TOO_LOW,
    CHAIN_ERROR,
    CHAIN_UNAVAILABLE,
    DEV_AUTH_DISABLED,
    RATE_UNAVAILABLE,
    REDEMPTION_COMING_SOON,
    NOT_CONFIGURED,
    RULES_REQUIRED,
    SIMULATION_FAILED,
    UNKNOWN_OUTCOME,
)

# HTTP status per code. VALIDATION defaults to 400; the request-schema handler
# uses 422 explicitly.
ERROR_STATUS: Final[Mapping[str, int]] = {
    VALIDATION: 400,
    AUTH: 401,
    NOT_FOUND: 404,
    PAYEE_NOT_ALLOWED: 403,
    OVER_CAP: 422,
    INSUFFICIENT_USDC: 422,
    DESK_INVENTORY: 409,
    DESK_PAUSED: 503,
    QUOTE_EXPIRED: 409,
    RATE_TOO_LOW: 409,
    CHAIN_ERROR: 502,
    CHAIN_UNAVAILABLE: 503,
    DEV_AUTH_DISABLED: 403,
    RATE_UNAVAILABLE: 503,
    REDEMPTION_COMING_SOON: 501,
    NOT_CONFIGURED: 503,
    RULES_REQUIRED: 409,
    SIMULATION_FAILED: 422,
    UNKNOWN_OUTCOME: 409,
}


class NairaError(Exception):
    """A domain error with a stable code and a safe message."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        detail: Any = None,
    ) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown NairaRail error code: {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status if status is not None else ERROR_STATUS[code]
        self.detail = detail

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "message": self.message,
        }
        if self.detail is not None:
            payload["detail"] = self.detail
        return payload

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"NairaError(code={self.code!r}, status={self.status}, message={self.message!r})"


def error_payload(
    code: str, message: str, *, detail: Any = None
) -> dict[str, Any]:
    return NairaError(code, message, detail=detail).to_payload()


def is_error_code(code: str) -> bool:
    return code in ERROR_CODES


__all__ = [
    "AUTH",
    "CHAIN_ERROR",
    "CHAIN_UNAVAILABLE",
    "DEV_AUTH_DISABLED",
    "DESK_INVENTORY",
    "DESK_PAUSED",
    "ERROR_CODES",
    "ERROR_STATUS",
    "INSUFFICIENT_USDC",
    "NOT_FOUND",
    "NOT_CONFIGURED",
    "NairaError",
    "OVER_CAP",
    "PAYEE_NOT_ALLOWED",
    "QUOTE_EXPIRED",
    "RATE_TOO_LOW",
    "RATE_UNAVAILABLE",
    "REDEMPTION_COMING_SOON",
    "RULES_REQUIRED",
    "SIMULATION_FAILED",
    "UNKNOWN_OUTCOME",
    "VALIDATION",
    "error_payload",
    "is_error_code",
]
