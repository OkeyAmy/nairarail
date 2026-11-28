"""Redemption of cNGN to a Nigerian bank account — adapter boundary.

This build does **not** redeem. The issuer API is a partnership boundary, not a
code path: it needs a merchant account (a ``cngn_test`` / ``cngn_live`` API key
with the *Redeem* permission), completed KYC, an AES-256-CBC encrypted request
body carrying a verified Nigerian bank account (CBN bank code + 10-digit
NUBAN), and the issuer's own settlement. See ``reports/feasibility-cngn.md``
§L11 and §6.

Two providers implement the same protocol:

``DisabledProvider``
    The default. Every call raises ``REDEMPTION_COMING_SOON`` with the issuer /
    KYC explanation. It never invents a bank payout or a fake order id.

``IssuerProvider``
    The documented skeleton. It knows the issuer endpoints and the required
    credentials, and returns ``NOT_CONFIGURED`` until a key, merchant
    verification and KYC actually exist. Even then it refuses to act in this
    build rather than simulate a payout.

Amounts are integer base units (cNGN has 6 decimals). NGN fiat is reported in
integer **kobo** (2 decimals), floored from cNGN at 1 cNGN = 1 NGN.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, runtime_checkable

from ..config import MICRO

BASE_UNITS = MICRO
KOBO_PER_NGN = 100
# cNGN base units (1e6) → kobo (1e2), with 1 cNGN == 1 NGN.
BASE_UNITS_PER_KOBO = BASE_UNITS // KOBO_PER_NGN

REDEMPTION_COMING_SOON = "REDEMPTION_COMING_SOON"
NOT_CONFIGURED = "NOT_CONFIGURED"
VALIDATION = "VALIDATION"
REDEMPTION_FAILED = "REDEMPTION_FAILED"
QUOTE_EXPIRED = "QUOTE_EXPIRED"

# Order states used by a future issuer integration. ``coming_soon`` is only a
# label for documentation; no provider in this build returns an order.
PENDING = "pending"
PROCESSING = "processing"
PAID = "paid"
FAILED = "failed"
COMING_SOON = "coming_soon"

REQUIRED_FOR_REDEMPTION = (
    "issuer merchant account",
    "API key with the Redeem permission (cngn_test or cngn_live)",
    "completed KYC",
    "verified Nigerian bank account (CBN bank code + 10-digit NUBAN)",
    "AES-256-CBC encrypted request body",
)

COMING_SOON_EXPLANATION = (
    "cNGN redemption to a Nigerian bank is not available in this build. It is "
    "an issuer partnership: it requires a merchant account, a cNGN API key "
    "with the Redeem permission, completed KYC and a verified Nigerian bank "
    "account (CBN bank code + 10-digit NUBAN). The issuer holds freeze "
    "authority and a permanent delegate over cNGN, so redemption is a claim on "
    "the issuer, not a bearer cash-out. No bank payout is simulated."
)

log = logging.getLogger("nairarail.integrations.redemption")


class RedemptionError(Exception):
    """Typed redemption failure.

    The codes here are integration-local (``REDEMPTION_COMING_SOON``,
    ``NOT_CONFIGURED``) because the shared API contract has no redemption
    endpoint yet. Use :meth:`to_payload` and let the caller decide the HTTP
    status (501/503 for the two above).
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "message": self.message,
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"RedemptionError(code={self.code!r}, message={self.message!r})"


class RedemptionUnavailable(RedemptionError):
    """The provider cannot serve this call (not live, not configured)."""


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RedemptionError(
            VALIDATION, f"{name} must be an integer base-unit amount"
        )
    if value <= 0:
        raise RedemptionError(VALIDATION, f"{name} must be greater than zero")
    return value


def _digits(value: Any, name: str, length: int) -> str:
    if not isinstance(value, str):
        raise RedemptionError(VALIDATION, f"{name} must be a string")
    text = value.strip()
    if len(text) != length or not text.isdigit():
        raise RedemptionError(
            VALIDATION,
            f"{name} must be exactly {length} digits",
            detail={"field": name},
        )
    return text


def ngn_kobo_for(amount_cngn: int) -> int:
    """Floor cNGN base units to integer kobo (1 cNGN == 1 NGN)."""

    if isinstance(amount_cngn, bool) or not isinstance(amount_cngn, int):
        raise RedemptionError(VALIDATION, "amount_cngn must be an integer")
    if amount_cngn < 0:
        raise RedemptionError(VALIDATION, "amount_cngn must be non-negative")
    return amount_cngn // BASE_UNITS_PER_KOBO


@dataclass(frozen=True, slots=True)
class BankAccount:
    """A Nigerian payout destination.

    ``bank_code`` is the 3-digit CBN code and ``account_number`` is the 10-digit
    NUBAN. Validation is structural only; the issuer performs name resolution.
    """

    bank_code: str
    account_number: str
    account_name: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "bank_code", _digits(self.bank_code, "bank_code", 3)
        )
        object.__setattr__(
            self,
            "account_number",
            _digits(self.account_number, "account_number", 10),
        )
        if not isinstance(self.account_name, str):
            raise RedemptionError(VALIDATION, "account_name must be a string")
        object.__setattr__(self, "account_name", self.account_name.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "bank_code": self.bank_code,
            "account_number": self.account_number,
            "account_name": self.account_name,
        }

    def masked(self) -> dict[str, Any]:
        """Safe for logs: never echo the full NUBAN."""

        return {
            "bank_code": self.bank_code,
            "account_number": f"******{self.account_number[-4:]}",
            "account_name": self.account_name,
        }


@dataclass(frozen=True, slots=True)
class RedemptionQuote:
    """A firm-ish redemption quote. ``ngn_kobo`` is what the bank would receive."""

    amount_cngn: int
    fee_cngn: int
    ngn_kobo: int
    rate_micro: int
    provider: str
    at: int
    expires_at: int
    bank: BankAccount | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.amount_cngn, "amount_cngn")
        if isinstance(self.fee_cngn, bool) or not isinstance(self.fee_cngn, int):
            raise RedemptionError(VALIDATION, "fee_cngn must be an integer")
        if self.fee_cngn < 0 or self.fee_cngn > self.amount_cngn:
            raise RedemptionError(VALIDATION, "fee_cngn is out of range")
        if isinstance(self.ngn_kobo, bool) or not isinstance(self.ngn_kobo, int):
            raise RedemptionError(VALIDATION, "ngn_kobo must be an integer")
        if self.ngn_kobo < 0:
            raise RedemptionError(VALIDATION, "ngn_kobo must be non-negative")
        _require_positive_int(self.rate_micro, "rate_micro")

    @property
    def net_cngn(self) -> int:
        return self.amount_cngn - self.fee_cngn

    def to_dict(self) -> dict[str, Any]:
        return {
            "amount_cngn": self.amount_cngn,
            "fee_cngn": self.fee_cngn,
            "net_cngn": self.net_cngn,
            "ngn_kobo": self.ngn_kobo,
            "rate_micro": self.rate_micro,
            "provider": self.provider,
            "at": self.at,
            "expires_at": self.expires_at,
            "bank": self.bank.to_dict() if self.bank else None,
        }


@dataclass(frozen=True, slots=True)
class RedemptionOrder:
    """An issuer-side redemption. Only a real issuer may produce one."""

    id: str
    status: str
    amount_cngn: int
    ngn_kobo: int
    provider: str
    created_at: int
    bank: BankAccount | None = None
    txid: str | None = None
    message: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise RedemptionError(VALIDATION, "order id must be a non-empty string")
        if self.status not in (PENDING, PROCESSING, PAID, FAILED):
            raise RedemptionError(VALIDATION, f"unknown order status: {self.status!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "amount_cngn": self.amount_cngn,
            "ngn_kobo": self.ngn_kobo,
            "provider": self.provider,
            "created_at": self.created_at,
            "bank": self.bank.masked() if self.bank else None,
            "txid": self.txid,
            "message": self.message,
        }


@runtime_checkable
class RedemptionProvider(Protocol):
    """cNGN → Nigerian bank, if and when the issuer lets us."""

    name: str

    def quote(
        self, amount_cngn: int, *, bank: BankAccount | None = None
    ) -> RedemptionQuote:
        ...

    def redeem(self, amount_cngn: int, bank: BankAccount) -> RedemptionOrder:
        ...

    def status(self, redemption_id: str) -> RedemptionOrder:
        ...


class DisabledProvider:
    """Default provider: honest refusal with the issuer/KYC explanation."""

    name = "disabled"
    available = False

    def quote(
        self, amount_cngn: int, *, bank: BankAccount | None = None
    ) -> RedemptionQuote:
        _require_positive_int(amount_cngn, "amount_cngn")
        raise self._coming_soon("quote")

    def redeem(self, amount_cngn: int, bank: BankAccount) -> RedemptionOrder:
        _require_positive_int(amount_cngn, "amount_cngn")
        if not isinstance(bank, BankAccount):
            raise RedemptionError(VALIDATION, "bank must be a BankAccount")
        raise self._coming_soon("redeem")

    def status(self, redemption_id: str) -> RedemptionOrder:
        raise self._coming_soon("status", detail={"redemption_id": redemption_id})

    def _coming_soon(
        self, action: str, *, detail: Mapping[str, Any] | None = None
    ) -> RedemptionUnavailable:
        return RedemptionUnavailable(
            REDEMPTION_COMING_SOON,
            COMING_SOON_EXPLANATION,
            detail={
                "provider": self.name,
                "action": action,
                "required": list(REQUIRED_FOR_REDEMPTION),
                **dict(detail or {}),
            },
        )


class IssuerProvider:
    """Documented issuer skeleton. Refuses until a real merchant account exists.

    Endpoints (from the issuer's public documentation, see
    ``reports/feasibility-cngn.md`` §L11):

    * ``GET  /v1/api/networks``
    * ``GET  /v1/api/banks``
    * ``POST /v1/api/redeemAsset``

    ``redeemAsset`` burns cNGN and pays NGN to a Nigerian bank. It requires a
    Bearer key (``cngn_test`` / ``cngn_live``) with the Redeem permission, an
    AES-256-CBC encrypted body, and a verified NUBAN. This adapter performs no
    HTTP calls and never fabricates a payout.
    """

    name = "issuer"
    BASE_URL = "https://api.cngn.co"
    NETWORKS_PATH = "/v1/api/networks"
    BANKS_PATH = "/v1/api/banks"
    REDEEM_PATH = "/v1/api/redeemAsset"
    API_KEY_ENV = "NR_CNGN_ISSUER_API_KEY"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        kyc_verified: bool = False,
        merchant_verified: bool = False,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        env = os.environ if environ is None else environ
        key = api_key if api_key is not None else env.get(self.API_KEY_ENV)
        if key is not None and not isinstance(key, str):
            raise ValueError("issuer API key must be a string")
        self._api_key = (key or "").strip() or None
        self.base_url = (
            base_url or env.get("NR_CNGN_ISSUER_BASE_URL") or self.BASE_URL
        ).rstrip("/")
        self.kyc_verified = bool(kyc_verified)
        self.merchant_verified = bool(merchant_verified)

    @property
    def configured(self) -> bool:
        """True only when a key, merchant verification and KYC are all present."""

        return bool(self._api_key) and self.merchant_verified and self.kyc_verified

    @property
    def available(self) -> bool:
        # Even a configured instance is a skeleton in this build.
        return False

    def endpoints(self) -> dict[str, str]:
        return {
            "networks": self.base_url + self.NETWORKS_PATH,
            "banks": self.base_url + self.BANKS_PATH,
            "redeem": self.base_url + self.REDEEM_PATH,
        }

    def requirements(self) -> tuple[str, ...]:
        return REQUIRED_FOR_REDEMPTION

    def quote(
        self, amount_cngn: int, *, bank: BankAccount | None = None
    ) -> RedemptionQuote:
        _require_positive_int(amount_cngn, "amount_cngn")
        if bank is not None and not isinstance(bank, BankAccount):
            raise RedemptionError(VALIDATION, "bank must be a BankAccount")
        raise self._blocked("quote")

    def redeem(self, amount_cngn: int, bank: BankAccount) -> RedemptionOrder:
        _require_positive_int(amount_cngn, "amount_cngn")
        if not isinstance(bank, BankAccount):
            raise RedemptionError(VALIDATION, "bank must be a BankAccount")
        raise self._blocked("redeem", detail={"bank": bank.masked()})

    def status(self, redemption_id: str) -> RedemptionOrder:
        if not isinstance(redemption_id, str) or not redemption_id.strip():
            raise RedemptionError(VALIDATION, "redemption_id must be a non-empty string")
        raise self._blocked("status", detail={"redemption_id": redemption_id})

    def _blocked(
        self, action: str, *, detail: Mapping[str, Any] | None = None
    ) -> RedemptionUnavailable:
        if not self._api_key:
            reason = "missing_api_key"
            message = (
                "The cNGN issuer API key is not configured. Set "
                f"{self.API_KEY_ENV} after the issuer issues a merchant key with "
                "the Redeem permission."
            )
        elif not self.merchant_verified:
            reason = "merchant_not_verified"
            message = (
                "The issuer merchant account is not verified; redemption cannot "
                "be requested."
            )
        elif not self.kyc_verified:
            reason = "kyc_not_verified"
            message = (
                "Issuer KYC is not complete; redemption cannot be requested."
            )
        else:
            reason = "adapter_not_implemented"
            message = (
                "The issuer adapter is a documented skeleton in this build. It "
                "performs no redeemAsset call and will not simulate a bank "
                "payout."
            )

        log.warning("redemption blocked: %s (%s)", reason, action)
        return RedemptionUnavailable(
            NOT_CONFIGURED,
            message,
            detail={
                "provider": self.name,
                "action": action,
                "reason": reason,
                "endpoints": self.endpoints(),
                "required": list(REQUIRED_FOR_REDEMPTION),
                **dict(detail or {}),
            },
        )

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        key = "set" if self._api_key else "unset"
        return (
            f"IssuerProvider(base_url={self.base_url!r}, api_key={key}, "
            f"merchant_verified={self.merchant_verified}, "
            f"kyc_verified={self.kyc_verified})"
        )


def _env_bool(env: Mapping[str, str], name: str) -> bool:
    return (env.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def redemption_provider_from_env(
    environ: Mapping[str, str] | None = None,
) -> RedemptionProvider:
    """``NR_REDEMPTION_PROVIDER``: ``disabled`` (default) or ``issuer``."""

    env = os.environ if environ is None else environ
    kind = (env.get("NR_REDEMPTION_PROVIDER") or "disabled").strip().lower()
    if kind in ("", "disabled", "none", "off"):
        return DisabledProvider()
    if kind == "issuer":
        return IssuerProvider(
            environ=env,
            kyc_verified=_env_bool(env, "NR_CNGN_ISSUER_KYC_VERIFIED"),
            merchant_verified=_env_bool(env, "NR_CNGN_ISSUER_MERCHANT_VERIFIED"),
        )
    raise ValueError(f"unsupported NR_REDEMPTION_PROVIDER: {kind!r}")


__all__ = [
    "BankAccount",
    "COMING_SOON",
    "COMING_SOON_EXPLANATION",
    "DisabledProvider",
    "FAILED",
    "IssuerProvider",
    "NOT_CONFIGURED",
    "PAID",
    "PENDING",
    "PROCESSING",
    "REDEMPTION_COMING_SOON",
    "REDEMPTION_FAILED",
    "REQUIRED_FOR_REDEMPTION",
    "RedemptionError",
    "RedemptionOrder",
    "RedemptionProvider",
    "RedemptionQuote",
    "RedemptionUnavailable",
    "VALIDATION",
    "ngn_kobo_for",
    "redemption_provider_from_env",
]
