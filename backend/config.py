"""Environment-driven configuration.

Money is never a float here. Amounts are integer base units (6 decimals) and
rates are integer micro NGN per USD (1_400_000_000 == 1,400.000000 NGN/USD).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Mapping

try:  # python-dotenv is a declared dependency; stay usable without it.
    from dotenv import load_dotenv as _load_dotenv
except ImportError:  # pragma: no cover - dependency is in requirements.txt
    _load_dotenv = None

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_repo_env() -> None:
    """Load the repo ``.env`` once, without overriding a real environment."""

    if _load_dotenv is None:
        return
    path = _REPO_ROOT / ".env"
    if path.is_file():
        try:
            _load_dotenv(path, override=False)
        except Exception:  # pragma: no cover - a malformed .env is not fatal
            pass


_load_repo_env()

MICRO = 1_000_000
BASE_UNITS = 1_000_000

DEFAULTS = {
    "NR_CLUSTER": "devnet",
    "NR_RPC": "https://api.devnet.solana.com",
    "NR_USDC_MINT": "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU",
    "NR_CNGN_MINT": "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg",
    "NR_DESK_KEYPAIR": "/tmp/giro-recipient.json",
    "NR_DESK_WALLET": "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u",
    "NR_TEST_PAYER_KEYPAIR": "/tmp/giro-test.json",
    "NR_DB": "backend/var/nairarail.db",
    "NR_API_HOST": "127.0.0.1",
    "NR_API_PORT": "8790",
    "NR_CHAIN_PORT": "8791",
    "NR_RATE_NGN_PER_USD": "1400",
    "NR_RATE_SOURCE": "jupiter",
    "NR_RATE_TTL_S": "30",
    "NR_RATE_MAX_STALE_S": "300",
    "NR_SPREAD_BPS": "200",
    "NR_MAX_PAYOUT_USDC": "5000000",
    "NR_WEEKLY_CAP_USDC": "20000000",
    "NR_DEV_MODE": "0",
    "NR_ALLOW_DEV_AUTH": "0",
    "NR_BOT_INTERNAL_TOKEN": "",
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


class ConfigError(ValueError):
    """Raised when an environment value cannot be parsed."""


def _read(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if value is None:
        return DEFAULTS[name]
    return value.strip()


def _int(env: Mapping[str, str], name: str) -> int:
    raw = _read(env, name)
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _positive_int(env: Mapping[str, str], name: str) -> int:
    value = _int(env, name)
    if value <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return value


def _bool(env: Mapping[str, str], name: str) -> bool:
    raw = _read(env, name).lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


@dataclass(frozen=True, slots=True)
class Config:
    """Immutable runtime configuration."""

    cluster: str = DEFAULTS["NR_CLUSTER"]
    rpc: str = DEFAULTS["NR_RPC"]
    usdc_mint: str = DEFAULTS["NR_USDC_MINT"]
    cngn_mint: str = DEFAULTS["NR_CNGN_MINT"]
    desk_keypair: str = DEFAULTS["NR_DESK_KEYPAIR"]
    desk_wallet: str = DEFAULTS["NR_DESK_WALLET"]
    test_payer_keypair: str = DEFAULTS["NR_TEST_PAYER_KEYPAIR"]
    db: str = DEFAULTS["NR_DB"]
    api_host: str = DEFAULTS["NR_API_HOST"]
    api_port: int = int(DEFAULTS["NR_API_PORT"])
    chain_port: int = int(DEFAULTS["NR_CHAIN_PORT"])
    chain_url: str = ""
    rate_ngn_per_usd: int = int(DEFAULTS["NR_RATE_NGN_PER_USD"])
    rate_source: str = DEFAULTS["NR_RATE_SOURCE"]
    rate_ttl_s: int = int(DEFAULTS["NR_RATE_TTL_S"])
    rate_max_stale_s: int = int(DEFAULTS["NR_RATE_MAX_STALE_S"])
    spread_bps: int = int(DEFAULTS["NR_SPREAD_BPS"])
    max_payout_usdc: int = int(DEFAULTS["NR_MAX_PAYOUT_USDC"])
    weekly_cap_usdc: int = int(DEFAULTS["NR_WEEKLY_CAP_USDC"])
    dev_mode: bool = False
    allow_dev_auth: bool = False
    bot_internal_token: str = field(default="", repr=False)
    # Non-contract knobs, safe defaults.
    quote_ttl_seconds: int = 45
    min_out_bps: int = 9950
    nonce_ttl_seconds: int = 300
    token_ttl_seconds: int = 86_400
    cors_origins: tuple[str, ...] = ("*",)
    version: str = "0.1.0"

    def __post_init__(self) -> None:
        if not self.chain_url:
            object.__setattr__(self, "chain_url", f"http://127.0.0.1:{self.chain_port}")
        if self.rate_ngn_per_usd <= 0:
            raise ConfigError("rate_ngn_per_usd must be greater than zero")
        if self.rate_source not in {"fixed", "jupiter"}:
            raise ConfigError("rate_source must be 'fixed' or 'jupiter'")
        if self.rate_ttl_s <= 0:
            raise ConfigError("rate_ttl_s must be greater than zero")
        if self.rate_max_stale_s < 0:
            raise ConfigError("rate_max_stale_s cannot be negative")
        if not 0 <= self.spread_bps < 10_000:
            raise ConfigError("spread_bps must be between 0 and 9999")
        if self.max_payout_usdc <= 0 or self.weekly_cap_usdc <= 0:
            raise ConfigError("payout caps must be greater than zero")
        if not 0 < self.min_out_bps <= 10_000:
            raise ConfigError("min_out_bps must be between 1 and 10000")
        if self.quote_ttl_seconds <= 0:
            raise ConfigError("quote_ttl_seconds must be greater than zero")
        if self.cluster != "devnet" and self.dev_mode:
            # There is no mainnet path in this build; refuse a mixed config.
            raise ConfigError("dev_mode is only valid on the devnet cluster")

    @property
    def rate_micro(self) -> int:
        """Desk rate in integer micro NGN per USD."""

        return self.rate_ngn_per_usd * MICRO

    def with_overrides(self, **changes: Any) -> "Config":
        """Return a copy with validated overrides (used by tests)."""

        return replace(self, **changes)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if environ is None else environ
        chain_port = _positive_int(env, "NR_CHAIN_PORT")
        chain_url = env.get("NR_CHAIN_URL", "").strip()
        origins = env.get("NR_CORS_ORIGINS", "*").strip() or "*"

        return cls(
            cluster=_read(env, "NR_CLUSTER"),
            rpc=_read(env, "NR_RPC"),
            usdc_mint=_read(env, "NR_USDC_MINT"),
            cngn_mint=_read(env, "NR_CNGN_MINT"),
            desk_keypair=_read(env, "NR_DESK_KEYPAIR"),
            desk_wallet=_read(env, "NR_DESK_WALLET"),
            test_payer_keypair=_read(env, "NR_TEST_PAYER_KEYPAIR"),
            db=_read(env, "NR_DB"),
            api_host=_read(env, "NR_API_HOST"),
            api_port=_positive_int(env, "NR_API_PORT"),
            chain_port=chain_port,
            chain_url=chain_url or f"http://127.0.0.1:{chain_port}",
            rate_ngn_per_usd=_positive_int(env, "NR_RATE_NGN_PER_USD"),
            rate_source=_read(env, "NR_RATE_SOURCE").lower(),
            rate_ttl_s=_positive_int(env, "NR_RATE_TTL_S"),
            rate_max_stale_s=_int(env, "NR_RATE_MAX_STALE_S"),
            spread_bps=_int(env, "NR_SPREAD_BPS"),
            max_payout_usdc=_positive_int(env, "NR_MAX_PAYOUT_USDC"),
            weekly_cap_usdc=_positive_int(env, "NR_WEEKLY_CAP_USDC"),
            dev_mode=_bool(env, "NR_DEV_MODE"),
            allow_dev_auth=_bool(env, "NR_ALLOW_DEV_AUTH"),
            bot_internal_token=_read(env, "NR_BOT_INTERNAL_TOKEN"),
            cors_origins=tuple(part.strip() for part in origins.split(",") if part.strip()),
        )

    def public_dict(self) -> dict[str, Any]:
        """The subset safe to expose on ``GET /v1/config``."""

        return {
            "cluster": self.cluster,
            "usdc_mint": self.usdc_mint,
            "cngn_mint": self.cngn_mint,
            "mints": {"usdc": self.usdc_mint, "cngn": self.cngn_mint},
            "desk": self.desk_wallet,
            "dev_mode": self.dev_mode,
            # Platform ceilings. The payer's signed rule caps are separate.
            "platform_max_payout_usdc": self.max_payout_usdc,
            "platform_weekly_cap_usdc": self.weekly_cap_usdc,
            # Fixed-source fallback only. Live rates come from GET /v1/rate.
            "rate_fallback_micro": self.rate_micro,
            "spread_bps": self.spread_bps,
            "version": self.version,
        }

    def as_dict(self) -> dict[str, Any]:
        """Full config for diagnostics. Key paths only, secrets redacted."""

        values = {field.name: getattr(self, field.name) for field in fields(self)}
        if values.get("bot_internal_token"):
            values["bot_internal_token"] = "<redacted>"
        return values


def load_config(environ: Mapping[str, str] | None = None) -> Config:
    return Config.from_env(environ)


__all__ = [
    "BASE_UNITS",
    "MICRO",
    "Config",
    "ConfigError",
    "DEFAULTS",
    "load_config",
]
