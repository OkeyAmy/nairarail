"""Rate sources for the USDC → cNGN corridor.

Money discipline
----------------
Rates are **integer micro NGN per USD**: ``1_400_000_000`` means 1,400.000000
NGN per USD. Nothing in this module accepts or returns a float for money. The
only ``Decimal`` is Jupiter's ``priceImpactPct``, which is a ratio, not money.

Sources
-------
``FixedRateSource``
    The configured desk rate (``NR_RATE_NGN_PER_USD``). Deterministic, always
    fresh; used on devnet and as the cold-start fallback.

``JupiterRateSource``
    A **read-only mainnet** quote for USDC → cNGN from
    ``https://lite-api.jup.ag/swap/v1/quote``. It only ever issues a ``GET``;
    it has no key material and cannot sign or submit a transaction. The quote
    is cached for ``NR_RATE_TTL_S`` seconds. When a refresh fails, the last good
    rate is returned with ``stale=True`` (up to ``NR_RATE_MAX_STALE_S``); after
    that the source falls back to a configured secondary source or raises
    :class:`RateUnavailable`.

The caller (desk/API) decides what a stale or unavailable rate means. A stale
rate must never back a *firm* quote without widening or holding it.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

import httpx

from ..config import MICRO, Config

# Mainnet mints (read-only reference; see docs/ARCHITECTURE.md §4).
MAINNET_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MAINNET_CNGN_MINT = "3jiqwBQVRC5zRwHyqvnkQurebJ5RNxg3F5fXMwaxgkv8"

JUPITER_QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"

DEFAULT_TTL_SECONDS = 30
DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_STALE_SECONDS = 300
DEFAULT_PROBE_USDC = 10_000_000  # 10 USDC in base units
DEFAULT_SLIPPAGE_BPS = 50

RATE_SOURCE_FIXED = "fixed"
RATE_SOURCE_JUPITER = "jupiter"

Clock = Callable[[], int]


class RateUnavailable(RuntimeError):
    """No fresh rate and no usable last-good rate.

    The API layer should map this to a refused quote (``DESK_PAUSED`` or
    ``RATE_TOO_LOW``) rather than serving a guessed number.
    """

    code = "RATE_UNAVAILABLE"

    def __init__(
        self,
        message: str,
        *,
        reason: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason or "unavailable"
        self.detail = dict(detail or {})

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "message": self.message,
            "detail": {"reason": self.reason, **self.detail},
        }


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


def _epoch(clock: Clock) -> int:
    return int(clock())


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat(
        timespec="seconds"
    )


@dataclass(frozen=True, slots=True)
class RateQuote:
    """A rate observation with its validity window.

    ``at`` and ``expires_at`` are epoch seconds (UTC). ``stale`` is set when the
    value is the last good rate served after a failed refresh; a stale quote is
    never a firm quote.
    """

    rate_micro: int
    source: str
    at: int
    expires_at: int
    stale: bool = False
    in_amount: int | None = None
    out_amount: int | None = None
    price_impact_pct: Decimal | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.rate_micro, "rate_micro")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source must be a non-empty string")
        if isinstance(self.at, bool) or not isinstance(self.at, int):
            raise ValueError("at must be an integer epoch")
        if isinstance(self.expires_at, bool) or not isinstance(self.expires_at, int):
            raise ValueError("expires_at must be an integer epoch")
        if self.expires_at < self.at:
            raise ValueError("expires_at must not be before at")
        for name in ("in_amount", "out_amount"):
            value = getattr(self, name)
            if value is not None:
                _require_positive_int(value, name)

    @property
    def at_iso(self) -> str:
        return _iso(self.at)

    @property
    def expires_at_iso(self) -> str:
        return _iso(self.expires_at)

    def is_fresh(self, now: int | None = None) -> bool:
        current = int(time.time()) if now is None else int(now)
        return not self.stale and self.at <= current < self.expires_at

    def age_seconds(self, now: int | None = None) -> int:
        current = int(time.time()) if now is None else int(now)
        return max(0, current - self.at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate_micro": self.rate_micro,
            "source": self.source,
            "at": self.at,
            "at_iso": self.at_iso,
            "expires_at": self.expires_at,
            "expires_at_iso": self.expires_at_iso,
            "stale": self.stale,
            "in_amount": self.in_amount,
            "out_amount": self.out_amount,
            "price_impact_pct": (
                str(self.price_impact_pct)
                if self.price_impact_pct is not None
                else None
            ),
        }


@runtime_checkable
class RateSource(Protocol):
    """A source of one USDC → NGN rate."""

    name: str

    def get_rate(self) -> RateQuote:
        """Return the current rate or raise :class:`RateUnavailable`."""


def ngn_per_usd_micro(value: int) -> int:
    """Convert whole NGN per USD (``1400``) to integer micro (``1_400_000_000``)."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("rate must be an integer")
    return _require_positive_int(value, "rate") * MICRO


class FixedRateSource:
    """The configured desk rate; always fresh, never stale."""

    name = RATE_SOURCE_FIXED

    def __init__(
        self,
        rate_micro: int,
        *,
        source: str = RATE_SOURCE_FIXED,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Clock = time.time,
    ) -> None:
        self.rate_micro = _require_positive_int(rate_micro, "rate_micro")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string")
        self.source = source
        self.ttl_seconds = _require_positive_int(ttl_seconds, "ttl_seconds")
        self._clock = clock

    @classmethod
    def from_config(
        cls, config: Config, *, ttl_seconds: int = DEFAULT_TTL_SECONDS, clock: Clock = time.time
    ) -> "FixedRateSource":
        """Use ``Config.rate_micro`` (already integer micro per the shared contract)."""

        return cls(config.rate_micro, ttl_seconds=ttl_seconds, clock=clock)

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Clock = time.time,
    ) -> "FixedRateSource":
        """Read ``NR_RATE_NGN_PER_USD`` as whole NGN per USD (``1400``).

        This matches ``backend/config.py`` and the documented ``.env``. Use
        :meth:`from_micro` when the value is already micro.
        """

        env = os.environ if environ is None else environ
        raw = (env.get("NR_RATE_NGN_PER_USD") or "1400").strip()
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(
                f"NR_RATE_NGN_PER_USD must be an integer, got {raw!r}"
            ) from exc
        return cls(ngn_per_usd_micro(value), ttl_seconds=ttl_seconds, clock=clock)

    @classmethod
    def from_micro(
        cls,
        rate_micro: int,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Clock = time.time,
    ) -> "FixedRateSource":
        return cls(rate_micro, ttl_seconds=ttl_seconds, clock=clock)

    def get_rate(self) -> RateQuote:
        now = _epoch(self._clock)
        return RateQuote(
            rate_micro=self.rate_micro,
            source=self.source,
            at=now,
            expires_at=now + self.ttl_seconds,
        )


class JupiterRateSource:
    """Read-only mainnet Jupiter quote for USDC → cNGN.

    The HTTP client is injectable so tests never touch the network. The class
    only performs ``GET`` requests; there is no signing path here.
    """

    name = RATE_SOURCE_JUPITER

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        quote_url: str = JUPITER_QUOTE_URL,
        input_mint: str = MAINNET_USDC_MINT,
        output_mint: str = MAINNET_CNGN_MINT,
        probe_amount: int = DEFAULT_PROBE_USDC,
        slippage_bps: int = DEFAULT_SLIPPAGE_BPS,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_stale_seconds: int | None = DEFAULT_MAX_STALE_SECONDS,
        fallback: RateSource | None = None,
        clock: Clock = time.time,
        logger: logging.Logger | None = None,
    ) -> None:
        if not isinstance(quote_url, str) or not quote_url.startswith(("http://", "https://")):
            raise ValueError("quote_url must be an http(s) URL")
        self.quote_url = quote_url
        self.input_mint = input_mint
        self.output_mint = output_mint
        self.probe_amount = _require_positive_int(probe_amount, "probe_amount")
        if isinstance(slippage_bps, bool) or not 0 <= int(slippage_bps) <= 10_000:
            raise ValueError("slippage_bps must be between 0 and 10000")
        self.slippage_bps = int(slippage_bps)
        self.ttl_seconds = _require_positive_int(ttl_seconds, "ttl_seconds")
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        self.timeout = float(timeout)
        if max_stale_seconds is not None:
            max_stale_seconds = _require_positive_int(
                max_stale_seconds, "max_stale_seconds"
            )
        self.max_stale_seconds = max_stale_seconds
        self.fallback = fallback
        self._client = client
        self._clock = clock
        self._log = logger or logging.getLogger("nairarail.integrations.rates")
        self._lock = threading.RLock()
        self._last: RateQuote | None = None
        self._last_until = 0

    # -- cache -------------------------------------------------------------
    def cached(self) -> RateQuote | None:
        with self._lock:
            return self._last

    def clear_cache(self) -> None:
        with self._lock:
            self._last = None
            self._last_until = 0

    # -- protocol ----------------------------------------------------------
    def get_rate(self) -> RateQuote:
        now = _epoch(self._clock)
        with self._lock:
            if (
                self._last is not None
                and not self._last.stale
                and now < self._last_until
            ):
                return self._last

            try:
                quote = self._fetch(now)
            except RateUnavailable as exc:
                return self._recover(exc, now)

            self._last = quote
            self._last_until = quote.expires_at
            return quote

    # -- recovery ----------------------------------------------------------
    def _recover(self, exc: RateUnavailable, now: int) -> RateQuote:
        last = self._last
        if last is not None:
            age = now - last.at
            if self.max_stale_seconds is None or age <= self.max_stale_seconds:
                self._log.warning(
                    "jupiter quote failed (%s); serving last good rate %ss old",
                    exc.reason,
                    age,
                )
                stale = replace(last, stale=True)
                self._last = stale
                return stale

        if self.fallback is not None:
            try:
                fallback_quote = self.fallback.get_rate()
            except Exception:  # noqa: BLE001 - fallback is best effort
                self._log.warning("configured rate fallback also failed")
            else:
                self._log.warning(
                    "jupiter quote failed (%s); using fallback %s",
                    exc.reason,
                    fallback_quote.source,
                )
                return replace(
                    fallback_quote,
                    source=f"{self.name}:fallback:{fallback_quote.source}",
                    stale=True,
                )

        raise exc

    # -- HTTP --------------------------------------------------------------
    def _params(self) -> dict[str, Any]:
        return {
            "inputMint": self.input_mint,
            "outputMint": self.output_mint,
            "amount": self.probe_amount,
            "slippageBps": self.slippage_bps,
        }

    def _fetch(self, now: int) -> RateQuote:
        params = self._params()
        try:
            if self._client is not None:
                response = self._client.get(
                    self.quote_url, params=params, timeout=self.timeout
                )
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.get(self.quote_url, params=params)
        except httpx.TimeoutException:
            raise RateUnavailable(
                "jupiter quote timed out",
                reason="timeout",
                detail={"timeout_s": self.timeout},
            ) from None
        except httpx.HTTPError as exc:
            raise RateUnavailable(
                "jupiter quote request failed",
                reason="transport",
                detail={"error": type(exc).__name__},
            ) from None

        if response.status_code != 200:
            raise RateUnavailable(
                "jupiter returned a non-200 status",
                reason="http_status",
                detail={
                    "status": response.status_code,
                    "body": response.text[:200],
                },
            )

        try:
            payload = response.json()
        except ValueError:
            raise RateUnavailable(
                "jupiter returned invalid JSON", reason="invalid_json"
            ) from None
        if not isinstance(payload, Mapping):
            raise RateUnavailable(
                "jupiter returned a non-object payload", reason="invalid_payload"
            )

        return self._parse(payload, now)

    def _parse(self, payload: Mapping[str, Any], now: int) -> RateQuote:
        error = payload.get("error") or payload.get("errorCode")
        if error:
            raise RateUnavailable(
                f"jupiter quote error: {error}",
                reason="no_route" if "ROUTE" in str(error).upper() else "upstream",
                detail={"error": str(error)[:200]},
            )

        out_raw = payload.get("outAmount")
        in_raw = payload.get("inAmount")
        if out_raw is None:
            raise RateUnavailable(
                "jupiter quote has no outAmount", reason="invalid_payload"
            )
        try:
            out_amount = int(str(out_raw))
            in_amount = int(str(in_raw)) if in_raw is not None else self.probe_amount
        except (TypeError, ValueError):
            raise RateUnavailable(
                "jupiter quote has non-integer amounts", reason="invalid_payload"
            ) from None
        if in_amount <= 0 or out_amount <= 0:
            raise RateUnavailable(
                "jupiter quote has a non-positive amount", reason="invalid_payload"
            )

        rate_micro = out_amount * MICRO // in_amount
        if rate_micro <= 0:
            raise RateUnavailable(
                "jupiter quote rounds to a zero rate", reason="invalid_payload"
            )

        impact: Decimal | None = None
        raw_impact = payload.get("priceImpactPct")
        if raw_impact is not None:
            try:
                parsed = Decimal(str(raw_impact))
            except (InvalidOperation, ValueError):
                parsed = None
            if parsed is not None and parsed.is_finite():
                impact = parsed

        return RateQuote(
            rate_micro=rate_micro,
            source=self.name,
            at=now,
            expires_at=now + self.ttl_seconds,
            in_amount=in_amount,
            out_amount=out_amount,
            price_impact_pct=impact,
        )


def rate_source_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    clock: Clock = time.time,
    client: httpx.Client | None = None,
    logger: logging.Logger | None = None,
) -> RateSource:
    """Build the configured source.

    ``NR_RATE_SOURCE`` is ``fixed`` (default) or ``jupiter``. When ``jupiter``
    is selected, the fixed rate is attached as a cold-start fallback.
    """

    env = os.environ if environ is None else environ
    try:
        ttl_seconds = int((env.get("NR_RATE_TTL_S") or str(DEFAULT_TTL_SECONDS)).strip())
    except ValueError as exc:
        raise ValueError("NR_RATE_TTL_S must be an integer") from exc

    kind = (env.get("NR_RATE_SOURCE") or RATE_SOURCE_FIXED).strip().lower()
    fixed = FixedRateSource.from_env(env, ttl_seconds=ttl_seconds, clock=clock)

    if kind in ("", RATE_SOURCE_FIXED):
        return fixed
    if kind != RATE_SOURCE_JUPITER:
        raise ValueError(f"unsupported NR_RATE_SOURCE: {kind!r}")

    try:
        timeout = float((env.get("NR_RATE_TIMEOUT_S") or str(DEFAULT_TIMEOUT_SECONDS)).strip())
        max_stale_raw = env.get("NR_RATE_MAX_STALE_S")
        max_stale = (
            int(max_stale_raw.strip())
            if max_stale_raw is not None and max_stale_raw.strip()
            else DEFAULT_MAX_STALE_SECONDS
        )
        probe = int(
            (env.get("NR_RATE_PROBE_USDC") or str(DEFAULT_PROBE_USDC)).strip()
        )
        quote_url = (
            env.get("NR_JUPITER_QUOTE_URL") or JUPITER_QUOTE_URL
        ).strip()
    except ValueError as exc:
        raise ValueError(
            "NR_RATE_TIMEOUT_S, NR_RATE_MAX_STALE_S and NR_RATE_PROBE_USDC "
            "must be numeric"
        ) from exc

    return JupiterRateSource(
        client=client,
        quote_url=quote_url,
        probe_amount=probe,
        ttl_seconds=ttl_seconds,
        timeout=timeout,
        max_stale_seconds=max_stale,
        fallback=fixed,
        clock=clock,
        logger=logger,
    )


def rate_source_from_config(
    config: Config,
    environ: Mapping[str, str] | None = None,
    *,
    clock: Clock = time.time,
    client: httpx.Client | None = None,
    logger: logging.Logger | None = None,
) -> RateSource:
    """Like :func:`rate_source_from_env`, but seeded by ``Config`` for the fixed leg."""

    env = dict(os.environ if environ is None else environ)
    env.setdefault("NR_RATE_NGN_PER_USD", str(config.rate_ngn_per_usd))
    return rate_source_from_env(env, clock=clock, client=client, logger=logger)


__all__ = [
    "DEFAULT_MAX_STALE_SECONDS",
    "DEFAULT_PROBE_USDC",
    "DEFAULT_SLIPPAGE_BPS",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_TTL_SECONDS",
    "FixedRateSource",
    "JUPITER_QUOTE_URL",
    "JupiterRateSource",
    "MAINNET_CNGN_MINT",
    "MAINNET_USDC_MINT",
    "RATE_SOURCE_FIXED",
    "RATE_SOURCE_JUPITER",
    "RateQuote",
    "RateSource",
    "RateUnavailable",
    "ngn_per_usd_micro",
    "rate_source_from_config",
    "rate_source_from_env",
]
