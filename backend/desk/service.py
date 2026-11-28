"""DeskService — quotes, fills, inventory and P&L for the NairaRail desk.

The desk is an RFQ counterparty, not a custodian. It publishes a firm quote with
an expiry and a maximum size, builds an atomic fill through the chain adapter,
and co-signs only a transaction that pays it USDC and spends its cNGN in the
same transaction.

The rate is **not** configured here. ``DeskService`` takes a
:class:`~backend.integrations.rates.RateSource` (default:
``rate_source_from_env()``) and calls ``get_rate()`` on every quote. The spread
is applied to that rate with integer math. A stale or unavailable rate refuses
the quote (``RATE_UNAVAILABLE``); it is never presented as firm.

Every amount is an integer in base units (6 decimals). Every rate is an integer
in micro NGN per USD (``1400_000000`` for 1400). No floats.

Errors are :class:`DeskError` with a ``code`` from the shared vocabulary in
``backend/INTERFACE.md`` §10 (plus ``RATE_UNAVAILABLE``). Chain adapter
failures are re-raised as ``DeskError`` so callers have one exception type.
"""

from __future__ import annotations

import inspect
import os
import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Mapping

from ..chain.client import ChainClient, ChainError
from ..integrations.rates import (
    DEFAULT_MAX_STALE_SECONDS,
    DEFAULT_PROBE_USDC,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_TTL_SECONDS,
    JUPITER_QUOTE_URL,
    RATE_SOURCE_FIXED,
    RATE_SOURCE_JUPITER,
    FixedRateSource,
    JupiterRateSource,
    RateQuote,
    RateSource,
    RateUnavailable,
)
from .inventory import Inventory, now_iso

BPS_DENOMINATOR = 10_000
MICRO = 1_000_000
BASE_UNITS = 1_000_000  # 6 decimals: 1 USDC/cNGN = 1_000_000 base units

# Codes from INTERFACE.md §10 that the desk can raise.
CODE_VALIDATION = "VALIDATION"
CODE_OVER_CAP = "OVER_CAP"
CODE_INSUFFICIENT_USDC = "INSUFFICIENT_USDC"
CODE_DESK_INVENTORY = "DESK_INVENTORY"
CODE_DESK_PAUSED = "DESK_PAUSED"
CODE_QUOTE_EXPIRED = "QUOTE_EXPIRED"
CODE_RATE_TOO_LOW = "RATE_TOO_LOW"
CODE_RATE_UNAVAILABLE = "RATE_UNAVAILABLE"
CODE_CHAIN_ERROR = "CHAIN_ERROR"
CODE_SIMULATION_FAILED = "SIMULATION_FAILED"
CODE_UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
CODE_NOT_FOUND = "NOT_FOUND"
CODE_VAULT_NOT_CONFIGURED = "VAULT_NOT_CONFIGURED"

# Chain codes the desk passes through unchanged.
_PASSTHROUGH = {
    "VALIDATION",
    "NOT_FOUND",
    "INSUFFICIENT_USDC",
    "DESK_INVENTORY",
    "SIMULATION_FAILED",
    "UNKNOWN_OUTCOME",
    "CHAIN_ERROR",
    "VAULT_NOT_CONFIGURED",
}

_AGENT_MODES = ("payer", "vault")

_B58 = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


class DeskError(Exception):
    """A typed desk failure."""

    def __init__(self, code: str, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    @property
    def txid(self) -> str | None:
        """Set for ``UNKNOWN_OUTCOME``/on-chain failures, so it is never lost."""
        if isinstance(self.detail, dict):
            value = self.detail.get("txid")
            return value if isinstance(value, str) else None
        return None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        if self.txid:
            out["txid"] = self.txid
        if self.detail is not None:
            out["detail"] = self.detail
        return out

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"DeskError(code={self.code!r}, message={self.message!r})"


def _int_env(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    text = str(raw).strip()
    if not text.isdigit():
        raise DeskError(CODE_VALIDATION, f"{name} must be a non-negative integer")
    return int(text)


DEFAULT_DESK_WALLET = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
DEFAULT_USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
DEFAULT_CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"


@dataclass(frozen=True)
class DeskConfig:
    """Static desk policy (no rate: that comes from the RateSource).

    ``max_rate_age_s`` is the oldest rate observation the desk will turn into a
    firm quote, on top of the source's own staleness policy.
    """

    spread_bps: int = 200
    max_usdc: int = 5_000_000
    min_usdc: int = 10_000
    slippage_bps: int = 50
    quote_ttl_s: int = 45
    max_rate_age_s: int = 300
    desk_wallet: str = DEFAULT_DESK_WALLET
    usdc_mint: str = DEFAULT_USDC_MINT
    cngn_mint: str = DEFAULT_CNGN_MINT
    paused: bool = False
    auto_sync: bool = True
    decimals: int = 6
    agent_mode: str = "payer"

    def __post_init__(self) -> None:
        if not 0 <= self.spread_bps < BPS_DENOMINATOR:
            raise DeskError(CODE_VALIDATION, "spread_bps must be in [0, 10000)")
        if not 0 <= self.slippage_bps < BPS_DENOMINATOR:
            raise DeskError(CODE_VALIDATION, "slippage_bps must be in [0, 10000)")
        if self.max_usdc <= 0:
            raise DeskError(CODE_VALIDATION, "max_usdc must be > 0")
        if self.min_usdc < 0 or self.min_usdc > self.max_usdc:
            raise DeskError(CODE_VALIDATION, "min_usdc must be in [0, max_usdc]")
        if not 1 <= self.quote_ttl_s <= 600:
            raise DeskError(CODE_VALIDATION, "quote_ttl_s must be in [1, 600]")
        if self.max_rate_age_s < 0:
            raise DeskError(CODE_VALIDATION, "max_rate_age_s cannot be negative")
        if self.decimals != 6:
            raise DeskError(CODE_VALIDATION, "this build only supports 6-decimal assets")
        if self.agent_mode not in _AGENT_MODES:
            raise DeskError(
                CODE_VALIDATION, 'agent_mode must be "payer" or "vault"'
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "DeskConfig":
        env = os.environ if env is None else env
        return cls(
            spread_bps=_int_env(env, "NR_SPREAD_BPS", 200),
            max_usdc=_int_env(env, "NR_MAX_PAYOUT_USDC", 5_000_000),
            min_usdc=_int_env(env, "NR_MIN_PAYOUT_USDC", 10_000),
            slippage_bps=_int_env(env, "NR_QUOTE_SLIPPAGE_BPS", 50),
            quote_ttl_s=_int_env(env, "NR_QUOTE_TTL_S", 45),
            max_rate_age_s=_int_env(env, "NR_RATE_MAX_STALE_S", 300),
            desk_wallet=env.get("NR_DESK_WALLET") or DEFAULT_DESK_WALLET,
            usdc_mint=env.get("NR_USDC_MINT") or DEFAULT_USDC_MINT,
            cngn_mint=env.get("NR_CNGN_MINT") or DEFAULT_CNGN_MINT,
            paused=(env.get("NR_DESK_PAUSED", "0") == "1"),
            auto_sync=(env.get("NR_DESK_AUTO_SYNC", "1") == "1"),
            agent_mode=(env.get("NR_AGENT_MODE") or "payer").strip().lower(),
        )

    @classmethod
    def from_config(cls, config: Any) -> "DeskConfig":
        """Adapt ``backend.config.Config`` (B1) without importing it."""

        return cls(
            spread_bps=int(getattr(config, "spread_bps", 200)),
            max_usdc=int(getattr(config, "max_payout_usdc", 5_000_000)),
            min_usdc=int(getattr(config, "min_payout_usdc", 10_000)),
            slippage_bps=int(getattr(config, "quote_slippage_bps", 50)),
            quote_ttl_s=int(getattr(config, "quote_ttl_seconds", 45)),
            max_rate_age_s=int(getattr(config, "rate_max_stale_s", 300)),
            desk_wallet=getattr(config, "desk_wallet", DEFAULT_DESK_WALLET),
            usdc_mint=getattr(config, "usdc_mint", DEFAULT_USDC_MINT),
            cngn_mint=getattr(config, "cngn_mint", DEFAULT_CNGN_MINT),
            paused=bool(getattr(config, "desk_paused", False)),
            agent_mode=(
                getattr(config, "agent_mode", None)
                or (os.environ.get("NR_AGENT_MODE") or "payer")
            ).strip().lower(),
        )


def _pubkey(value: Any, field: str) -> str:
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        raise DeskError(CODE_VALIDATION, f"{field} is not a base58 public key")
    if any(ch not in _B58 for ch in value):
        raise DeskError(CODE_VALIDATION, f"{field} is not a base58 public key")
    return value


def _base_units(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise DeskError(CODE_VALIDATION, f"{field} must be an integer, not a bool")
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str) and value.isdigit():
        amount = int(value)
    else:
        raise DeskError(
            CODE_VALIDATION,
            f"{field} must be a non-negative integer in base units (int or digit string)",
        )
    if amount < 0:
        raise DeskError(CODE_VALIDATION, f"{field} must be >= 0")
    return amount


class DeskService:
    """Quote -> build -> submit for a single desk wallet."""

    def __init__(
        self,
        chain: ChainClient | None = None,
        config: DeskConfig | Any | None = None,
        *,
        rate_source: RateSource | None = None,
        inventory: Inventory | None = None,
        clock=None,
    ) -> None:
        # ``LazyDeskPort`` (B1) constructs ``DeskService(config)``; accept that.
        if chain is not None and config is None and not hasattr(chain, "build_fill"):
            config, chain = chain, None

        self._clock = clock or (lambda: datetime.now(timezone.utc).timestamp())

        if config is None:
            self.cfg = DeskConfig.from_env()
            source_config = None
        elif isinstance(config, DeskConfig):
            self.cfg = config
            source_config = None
        else:
            self.cfg = DeskConfig.from_config(config)
            source_config = config

        self.chain = chain if chain is not None else ChainClient()
        if rate_source is None:
            rate_source = self._build_rate_source(source_config)
        self.rate_source = rate_source
        self._last_rate: RateQuote | None = None

        self.inventory = inventory or Inventory()
        self._paused = self.cfg.paused
        self._synced = False
        self._last_sync = 0.0
        self._lock = threading.RLock()

    def _build_rate_source(self, config: Any | None) -> RateSource:
        """Default source from the environment (or B1's Config), never guessed.

        ``NR_RATE_SOURCE=jupiter`` is honoured. A Jupiter source built here has
        **no** fixed fallback: if Jupiter is down, the quote is
        ``RATE_UNAVAILABLE`` instead of a firm 1,400 rate.
        """
        env = dict(os.environ)
        if config is not None:
            rate_ngn = getattr(config, "rate_ngn_per_usd", None)
            if rate_ngn is not None:
                env["NR_RATE_NGN_PER_USD"] = str(rate_ngn)
            source_name = getattr(config, "rate_source", None)
            if source_name:
                env["NR_RATE_SOURCE"] = str(source_name)
            for attr, name in (
                ("rate_ttl_s", "NR_RATE_TTL_S"),
                ("rate_max_stale_s", "NR_RATE_MAX_STALE_S"),
            ):
                value = getattr(config, attr, None)
                if value is not None:
                    env[name] = str(value)

        kind = (env.get("NR_RATE_SOURCE") or RATE_SOURCE_FIXED).strip().lower()
        try:
            ttl_seconds = int((env.get("NR_RATE_TTL_S") or str(DEFAULT_TTL_SECONDS)).strip())
        except ValueError as exc:
            raise DeskError(CODE_VALIDATION, "NR_RATE_TTL_S must be an integer") from exc
        if ttl_seconds <= 0:
            raise DeskError(CODE_VALIDATION, "NR_RATE_TTL_S must be > 0")

        if kind in ("", RATE_SOURCE_FIXED):
            return FixedRateSource.from_env(env, ttl_seconds=ttl_seconds, clock=self._clock)

        if kind != RATE_SOURCE_JUPITER:
            raise DeskError(
                CODE_VALIDATION, f"unsupported NR_RATE_SOURCE: {kind!r}"
            )

        try:
            timeout = float(
                (env.get("NR_RATE_TIMEOUT_S") or str(DEFAULT_TIMEOUT_SECONDS)).strip()
            )
            max_stale = int(
                (env.get("NR_RATE_MAX_STALE_S") or str(DEFAULT_MAX_STALE_SECONDS)).strip()
            )
            probe = int(
                (env.get("NR_RATE_PROBE_USDC") or str(DEFAULT_PROBE_USDC)).strip()
            )
        except ValueError as exc:
            raise DeskError(
                CODE_VALIDATION,
                "NR_RATE_TIMEOUT_S, NR_RATE_MAX_STALE_S and NR_RATE_PROBE_USDC "
                "must be numeric",
            ) from exc

        return JupiterRateSource(
            quote_url=(env.get("NR_JUPITER_QUOTE_URL") or JUPITER_QUOTE_URL).strip(),
            probe_amount=probe,
            ttl_seconds=ttl_seconds,
            timeout=timeout,
            max_stale_seconds=max_stale,
            fallback=None,
            clock=self._clock,
        )

    # ------------------------------------------------------------------ clock

    def _now(self) -> float:
        return float(self._clock())

    # ------------------------------------------------------------- lifecycle

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self) -> bool:
        with self._lock:
            self._paused = True
        return self._paused

    def resume(self) -> bool:
        with self._lock:
            self._paused = False
        return self._paused

    def configure(self, **changes: Any) -> DeskConfig:
        """Replace policy values (spread, caps, TTL). Never the rate."""
        if "rate_micro" in changes:
            raise DeskError(
                CODE_VALIDATION,
                "the rate is owned by the RateSource; change NR_RATE_SOURCE, not the desk",
            )
        with self._lock:
            cfg = replace(self.cfg, **changes)
            self.cfg = cfg
        return cfg

    def sync(self) -> dict[str, Any]:
        """Reconcile inventory from the desk's on-chain balances."""
        try:
            balances = self.chain.balances(self.cfg.desk_wallet)
        except ChainError as exc:
            raise DeskError(
                CODE_CHAIN_ERROR if exc.code not in _PASSTHROUGH else exc.code,
                f"could not read desk balances: {exc.message}",
                exc.detail,
            ) from exc
        with self._lock:
            self.inventory.set_balances(int(balances["usdc"]), int(balances["cngn"]), self._now())
            self._synced = True
            self._last_sync = self._now()
        return self.inventory.snapshot()

    def _ensure_synced(self) -> None:
        if not self.cfg.auto_sync:
            return
        # The desk's on-chain balance changes when a payout or a manual
        # top-up lands. Cache it briefly, but never forever.
        if self._synced and (self._now() - self._last_sync) < 10.0:
            return
        self.sync()

    def _resolve_mode(self, mode: str | None) -> str:
        """The mode for one call: explicit, else the desk's configured default."""
        resolved = self.cfg.agent_mode if mode is None else mode
        if resolved not in _AGENT_MODES:
            raise DeskError(CODE_VALIDATION, 'mode must be "payer" or "vault"')
        return resolved

    @staticmethod
    def _accepts_mode(method: Any) -> bool:
        """Whether a chain implementation's signature takes ``mode``.

        Older port implementations and test doubles predate vault mode; payer
        mode must keep calling them exactly as before.
        """
        try:
            return "mode" in inspect.signature(method).parameters
        except (TypeError, ValueError):
            return False

    # ------------------------------------------------------------------ quote

    def _get_rate(self, now: int | None = None) -> RateQuote:
        """Current rate or ``RATE_UNAVAILABLE``. Never invents a number."""
        now = int(self._now()) if now is None else int(now)
        try:
            rate = self.rate_source.get_rate()
        except RateUnavailable as exc:
            detail: dict[str, Any] = {"reason": exc.reason}
            detail.update(exc.detail)
            raise DeskError(
                CODE_RATE_UNAVAILABLE,
                f"rate source unavailable: {exc.message}",
                detail,
            ) from exc
        except DeskError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken source is not a rate
            raise DeskError(
                CODE_RATE_UNAVAILABLE,
                "rate source failed; refusing to quote a guessed rate",
                {"error": type(exc).__name__},
            ) from exc

        if not isinstance(rate, RateQuote):
            rate = RateQuote(
                rate_micro=int(rate.rate_micro),
                source=str(rate.source),
                at=int(rate.at),
                expires_at=int(rate.expires_at),
                stale=bool(getattr(rate, "stale", False)),
            )
        if rate.rate_micro <= 0:
            raise DeskError(CODE_RATE_UNAVAILABLE, "rate source returned a non-positive rate")

        age = max(0, now - rate.at)
        if rate.stale:
            raise DeskError(
                CODE_RATE_UNAVAILABLE,
                "rate source is serving a stale rate; refusing a firm quote",
                {"source": rate.source, "age_s": age, "stale": True},
            )
        if now >= rate.expires_at:
            raise DeskError(
                CODE_RATE_UNAVAILABLE,
                "rate observation has expired; refusing a firm quote",
                {"source": rate.source, "age_s": age, "rate_expires_at": rate.expires_at},
            )
        if age > self.cfg.max_rate_age_s:
            raise DeskError(
                CODE_RATE_UNAVAILABLE,
                "rate is older than the desk's maximum age",
                {
                    "source": rate.source,
                    "age_s": age,
                    "max_rate_age_s": self.cfg.max_rate_age_s,
                },
            )
        with self._lock:
            self._last_rate = rate
        return rate

    def _quote_amounts(self, amount_in_usdc: int, rate_micro: int) -> dict[str, int]:
        """Pure integer quote math: apply the spread to the source rate."""
        rate_out_micro = rate_micro * (BPS_DENOMINATOR - self.cfg.spread_bps) // BPS_DENOMINATOR
        amount_out_cngn = amount_in_usdc * rate_out_micro // MICRO
        gross_cngn = amount_in_usdc * rate_micro // MICRO
        fee_usdc = amount_in_usdc * self.cfg.spread_bps // BPS_DENOMINATOR
        min_out_cngn = (
            amount_out_cngn * (BPS_DENOMINATOR - self.cfg.slippage_bps) // BPS_DENOMINATOR
        )
        return {
            "rate_out_micro": rate_out_micro,
            "gross_cngn": gross_cngn,
            "amount_out_cngn": amount_out_cngn,
            "fee_usdc": fee_usdc,
            "min_out_cngn": min_out_cngn,
        }

    def quote(self, amount_in_usdc: Any, *, now: float | None = None) -> dict[str, Any]:
        """A firm quote, valid for ``quote_ttl_s`` seconds, priced from the source."""
        amount = _base_units(amount_in_usdc, "amount_in_usdc")
        with self._lock:
            paused = self._paused
            cfg = self.cfg
        if paused:
            raise DeskError(CODE_DESK_PAUSED, "the desk is paused and is not quoting")
        if amount <= 0:
            raise DeskError(CODE_VALIDATION, "amount_in_usdc must be > 0")
        if amount < cfg.min_usdc:
            raise DeskError(
                CODE_VALIDATION,
                f"amount is below the desk minimum of {cfg.min_usdc} base units",
                {"min_usdc": cfg.min_usdc},
            )
        if amount > cfg.max_usdc:
            raise DeskError(
                CODE_OVER_CAP,
                f"amount is above the desk maximum of {cfg.max_usdc} base units",
                {"max_usdc": cfg.max_usdc},
            )

        issued_at = self._now() if now is None else float(now)
        rate = self._get_rate(int(issued_at))
        amounts = self._quote_amounts(amount, rate.rate_micro)
        if amounts["amount_out_cngn"] <= 0:
            raise DeskError(CODE_VALIDATION, "amount is too small to produce any cNGN")
        if amounts["min_out_cngn"] <= 0:
            raise DeskError(CODE_VALIDATION, "amount is too small to produce a minimum out")

        self._ensure_synced()
        with self._lock:
            if not self.inventory.can_cover(amounts["amount_out_cngn"]):
                raise DeskError(
                    CODE_DESK_INVENTORY,
                    "desk cNGN inventory is below the payout amount",
                    {
                        "have_cngn": self.inventory.cngn,
                        "need_cngn": amounts["amount_out_cngn"],
                    },
                )

        expires_at = int(issued_at) + cfg.quote_ttl_s
        rate_at_iso = now_iso(rate.at)
        rate_expires_iso = now_iso(rate.expires_at)
        return {
            "quote_id": f"q_{uuid.uuid4().hex[:16]}",
            "status": "quoted",
            "desk": cfg.desk_wallet,
            "amount_in_usdc": amount,
            # Market rate from the source (pre-spread) is what the receipt binds.
            "rate_micro": rate.rate_micro,
            # The rate the payer actually gets after the desk spread.
            "rate_out_micro": amounts["rate_out_micro"],
            "spread_bps": cfg.spread_bps,
            "amount_out_cngn": amounts["amount_out_cngn"],
            "min_out_cngn": amounts["min_out_cngn"],
            "fee_usdc": amounts["fee_usdc"],
            "slippage_bps": cfg.slippage_bps,
            # Rate provenance (epoch seconds and ISO).
            "source": rate.source,
            "at": rate.at,
            "expires_at": rate.expires_at,
            "stale": rate.stale,
            "rate_at_iso": rate_at_iso,
            "rate_expires_at_iso": rate_expires_iso,
            "rate_age_s": max(0, int(issued_at) - rate.at),
            "rate": {
                "rate_micro": rate.rate_micro,
                "source": rate.source,
                "at": rate.at,
                "expires_at": rate.expires_at,
                "stale": rate.stale,
            },
            # Firm quote window (the desk's promise, separate from the rate TTL).
            "issued_at": now_iso(issued_at),
            "quote_expires_at": expires_at,
            "quote_expires_at_iso": now_iso(expires_at),
            "expires_at_epoch": expires_at,
            "ttl_s": cfg.quote_ttl_s,
            "max_usdc": cfg.max_usdc,
            "usdc_mint": cfg.usdc_mint,
            "cngn_mint": cfg.cngn_mint,
        }

    # ------------------------------------------------------------------ build

    def build(
        self,
        payer: Any,
        recipient: Any,
        quote: Mapping[str, Any],
        *,
        mode: str | None = None,
        vault: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build the unsigned fill for a quote.

        ``mode="vault"`` spends the mandate's USDC vault: the agent signs and the
        payer does not. ``mode=None`` uses ``NR_AGENT_MODE``.
        ``quote`` may be a mapping or any object with ``.get`` (B1's domain
        ``Quote`` implements both, including ``quote_id``/``expires_at_epoch``).
        """
        payer_key = _pubkey(payer, "payer")
        recipient_key = _pubkey(recipient, "recipient")
        if not isinstance(quote, Mapping) and not hasattr(quote, "get"):
            raise DeskError(CODE_VALIDATION, "quote must be an object with .get")

        with self._lock:
            cfg = self.cfg
            paused = self._paused
        if paused:
            raise DeskError(CODE_DESK_PAUSED, "the desk is paused and will not build fills")
        resolved_mode = self._resolve_mode(mode)

        amount_in = _base_units(quote.get("amount_in_usdc"), "quote.amount_in_usdc")
        amount_out = _base_units(quote.get("amount_out_cngn"), "quote.amount_out_cngn")
        rate_micro = _base_units(quote.get("rate_micro"), "quote.rate_micro")
        expires_at = _base_units(quote.get("expires_at_epoch"), "quote.expires_at_epoch")
        if amount_in <= 0 or amount_out <= 0 or rate_micro <= 0:
            raise DeskError(CODE_VALIDATION, "quote amounts must be > 0")
        if amount_in > cfg.max_usdc:
            raise DeskError(CODE_OVER_CAP, "quote is above the desk maximum", {"max_usdc": cfg.max_usdc})
        if payer_key == cfg.desk_wallet:
            raise DeskError(CODE_VALIDATION, "payer must not be the desk wallet")
        if quote.get("desk") not in (None, cfg.desk_wallet):
            raise DeskError(CODE_VALIDATION, "quote belongs to another desk")
        if self._now() >= expires_at:
            raise DeskError(
                CODE_QUOTE_EXPIRED,
                "quote has expired; request a new quote",
                {"expires_at_epoch": expires_at, "now": int(self._now())},
            )

        # Re-derive the payout from the rate bound into the quote, so a tampered
        # amount_out cannot ride an otherwise valid quote.
        expected_out = self._quote_amounts(amount_in, rate_micro)["amount_out_cngn"]
        if amount_out != expected_out:
            raise DeskError(
                CODE_VALIDATION,
                "quote amount_out_cngn does not match the desk's integer math",
                {"quote": amount_out, "expected": expected_out},
            )

        with self._lock:
            if not self.inventory.can_cover(amount_out):
                raise DeskError(
                    CODE_DESK_INVENTORY,
                    "desk cNGN inventory dropped below this quote",
                    {
                        "have_cngn": self.inventory.cngn,
                        "need_cngn": amount_out,
                    },
                )

        nonce = str(quote.get("quote_id") or f"q_{uuid.uuid4().hex[:16]}")
        call = {
            "payer": payer_key,
            "desk": cfg.desk_wallet,
            "recipient": recipient_key,
            "usdc": amount_in,
            "cngn": amount_out,
            "rate_micro": rate_micro,
            "nonce": nonce,
        }
        supports_mode = self._accepts_mode(self.chain.build_fill)
        if supports_mode:
            call["mode"] = resolved_mode
            if vault is not None:
                call["vault"] = dict(vault)
        elif resolved_mode == "vault":
            raise DeskError(
                CODE_VALIDATION, "chain adapter does not support vault mode"
            )
        try:
            built = self.chain.build_fill(**call)
        except ChainError as exc:
            raise DeskError(
                exc.code if exc.code in _PASSTHROUGH else CODE_CHAIN_ERROR,
                exc.message,
                exc.detail,
            ) from exc

        result = dict(built)
        result["mode"] = built.get("mode") or resolved_mode
        result["quote"] = {
            "quote_id": nonce,
            "amount_in_usdc": amount_in,
            "amount_out_cngn": amount_out,
            "min_out_cngn": int(quote.get("min_out_cngn", 0)),
            "rate_micro": rate_micro,
            "rate_out_micro": self._quote_amounts(amount_in, rate_micro)["rate_out_micro"],
            "source": quote.get("source"),
            "spread_bps": cfg.spread_bps,
            "expires_at_epoch": expires_at,
        }
        return result

    # ----------------------------------------------------------------- submit

    def submit(
        self,
        signed_tx: Any,
        *,
        sign_payer: bool = False,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """Submit a signed fill, then update inventory and P&L.

        In vault mode the chain adapter signs with the agent + desk; passing
        ``sign_payer`` is refused.
        """
        if not isinstance(signed_tx, str) or not signed_tx:
            raise DeskError(CODE_VALIDATION, "signed_tx must be a base64 transaction string")
        resolved_mode = self._resolve_mode(mode)
        if resolved_mode == "vault" and sign_payer:
            raise DeskError(
                CODE_VALIDATION, "sign_payer is not available in vault mode"
            )
        supports_mode = self._accepts_mode(self.chain.submit_fill)
        if not supports_mode and resolved_mode == "vault":
            raise DeskError(
                CODE_VALIDATION, "chain adapter does not support vault mode"
            )
        try:
            if supports_mode:
                result = self.chain.submit_fill(
                    signed_tx, sign_payer=sign_payer, mode=resolved_mode
                )
            else:
                result = self.chain.submit_fill(signed_tx, sign_payer=sign_payer)
        except ChainError as exc:
            detail = dict(exc.detail) if isinstance(exc.detail, dict) else exc.detail
            with self._lock:
                self.inventory.record_failure(exc.code, self._now())
            raise DeskError(
                exc.code if exc.code in _PASSTHROUGH else CODE_CHAIN_ERROR,
                exc.message,
                detail,
            ) from exc

        memo = result.get("memo_json") or {}
        usdc_in = int(str(result.get("usdc", memo.get("usdc", "0"))))
        cngn_out = int(str(result.get("cngn", memo.get("cngn", "0"))))
        fee_usdc = usdc_in * self.cfg.spread_bps // BPS_DENOMINATOR
        txid = str(result.get("txid") or "")
        if not txid:
            raise DeskError(CODE_UNKNOWN_OUTCOME, "chain adapter returned no txid")

        with self._lock:
            applied = self.inventory.apply_fill(
                usdc_in=usdc_in,
                cngn_out=cngn_out,
                fee_usdc=fee_usdc,
                txid=txid,
                now=self._now(),
            )
            snapshot = self.inventory.snapshot()

        out = dict(result)
        out["mode"] = result.get("mode") or resolved_mode
        out["usdc"] = usdc_in
        out["cngn"] = cngn_out
        out["fee_usdc"] = fee_usdc
        out["applied"] = applied
        out["inventory"] = snapshot
        out["pnl"] = snapshot["pnl"]
        return out

    # ------------------------------------------------------------------ state

    def state(self) -> dict[str, Any]:
        """DeskState for the API."""
        with self._lock:
            cfg = self.cfg
            snapshot = self.inventory.snapshot()
            paused = self._paused
            last_rate = self._last_rate
        fresh: RateQuote | None = None
        now = int(self._now())
        expired = (
            last_rate is not None
            and (
                last_rate.stale
                or (last_rate.expires_at and int(last_rate.expires_at) <= now)
            )
        )
        if last_rate is None or expired:
            try:
                fresh = self._get_rate(now)
                last_rate = fresh
            except DeskError:
                # Keep the last observation so the API can report it as stale,
                # but never pretend it is fresh.
                pass
        return {
            "desk": cfg.desk_wallet,
            "usdc": snapshot["usdc"],
            "cngn": snapshot["cngn"],
            "rate_micro": last_rate.rate_micro if last_rate is not None else 0,
            "rate_out_micro": (
                last_rate.rate_micro * (BPS_DENOMINATOR - cfg.spread_bps) // BPS_DENOMINATOR
                if last_rate is not None
                else 0
            ),
            "rate_source": last_rate.source if last_rate is not None else None,
            "rate_at": last_rate.at if last_rate is not None else None,
            "rate_stale": last_rate.stale if last_rate is not None else None,
            "spread_bps": cfg.spread_bps,
            "max_usdc": cfg.max_usdc,
            "min_usdc": cfg.min_usdc,
            "paused": paused,
            "agent_mode": cfg.agent_mode,
            "updated_at": snapshot["updated_at"],
            "quote_ttl_s": cfg.quote_ttl_s,
            "slippage_bps": cfg.slippage_bps,
            "usdc_mint": cfg.usdc_mint,
            "cngn_mint": cfg.cngn_mint,
            "inventory": {
                "usdc": snapshot["usdc"],
                "cngn": snapshot["cngn"],
            },
            "pnl": snapshot["pnl"],
        }
