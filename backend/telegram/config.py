"""Environment-driven Telegram configuration.

The bot token is read from ``NR_TELEGRAM_BOT_TOKEN`` and is never printed or
stored. The link service's shared secret is read from
``NR_BOT_INTERNAL_TOKEN`` and is equally env-only; neither value is rendered by
``repr``. API/public URLs follow the shared backend defaults so a local dev
stack works with no extra environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import quote

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


class TelegramConfigError(ValueError):
    """A required Telegram setting is missing or malformed."""


def _read(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name)
    if value is None:
        return default
    return value.strip()


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _read(env, name, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise TelegramConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _read(env, name, str(default))
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise TelegramConfigError(f"{name} must be a number, got {raw!r}") from exc


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _read(env, name, "1" if default else "0").lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise TelegramConfigError(f"{name} must be a boolean, got {raw!r}")


@dataclass(frozen=True, slots=True)
class TelegramConfig:
    """Everything the bot needs that is not the API/Bot clients themselves."""

    bot_token: str = field(default="", repr=False)
    bot_username: str = "NairaRail_bot"
    api_url: str = "http://127.0.0.1:8790"
    link_api_url: str = ""
    public_url: str = ""
    db_path: str = "backend/var/nairarail.db"
    bot_internal_token: str = field(default="", repr=False)
    dev_mode: bool = True
    approvals_enabled: bool = False
    rate_source: str = "desk"
    poll_timeout: int = 25
    request_timeout: float = 40.0
    api_timeout: float = 10.0
    rate_capacity: int = 10
    rate_refill_seconds: float = 2.0
    quote_ttl_seconds: int = 45
    connect_ttl_seconds: int = 600
    rate_stale_seconds: int = 120
    receipts_limit: int = 5

    def __post_init__(self) -> None:
        object.__setattr__(self, "bot_username", str(self.bot_username).lstrip("@"))
        if not self.public_url:
            object.__setattr__(self, "public_url", self.api_url.rstrip("/"))
        if not self.link_api_url:
            object.__setattr__(self, "link_api_url", self.api_url.rstrip("/"))
        if self.poll_timeout <= 0:
            raise TelegramConfigError("poll_timeout must be greater than zero")
        if self.request_timeout <= 0 or self.api_timeout <= 0:
            raise TelegramConfigError("request timeouts must be greater than zero")
        if self.rate_capacity <= 0:
            raise TelegramConfigError("rate_capacity must be greater than zero")
        if self.rate_refill_seconds <= 0:
            raise TelegramConfigError("rate_refill_seconds must be greater than zero")
        if self.quote_ttl_seconds <= 0:
            raise TelegramConfigError("quote_ttl_seconds must be greater than zero")
        if self.connect_ttl_seconds <= 0:
            raise TelegramConfigError("connect_ttl_seconds must be greater than zero")
        if self.rate_stale_seconds <= 0:
            raise TelegramConfigError("rate_stale_seconds must be greater than zero")
        if self.receipts_limit <= 0:
            raise TelegramConfigError("receipts_limit must be greater than zero")

    @property
    def receipt_base(self) -> str:
        return self.public_url.rstrip("/")

    def receipt_url(self, receipt_id: str) -> str:
        """Public receipt page for a receipt id."""

        return f"{self.receipt_base}/r/{receipt_id}"

    def payout_url(self, payout_id: str) -> str:
        return f"{self.receipt_base}/payouts/{payout_id}"

    def sign_url(self, payout_id: str) -> str:
        """The payer app page that signs one built payout."""

        return f"{self.receipt_base}/app/sign/{quote(str(payout_id), safe='')}"

    def link_url(self, code: str) -> str:
        """The web page that binds a wallet to this Telegram account."""

        return f"{self.receipt_base}/link?code={quote(str(code), safe='')}"

    @property
    def rules_url(self) -> str:
        """The web rules/consent page for this payer."""

        return f"{self.receipt_base}/app#rules"

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        require_token: bool = False,
    ) -> "TelegramConfig":
        env = os.environ if environ is None else environ
        token = _read(env, "NR_TELEGRAM_BOT_TOKEN", "")
        if require_token and not token:
            raise TelegramConfigError(
                "NR_TELEGRAM_BOT_TOKEN is required: create a bot with @BotFather "
                "and set the token in the environment"
            )
        return cls(
            bot_token=token,
            bot_username=_read(env, "NR_TELEGRAM_BOT_USERNAME", "NairaRail_bot"),
            api_url=_read(env, "NR_API_URL", "http://127.0.0.1:8790").rstrip("/"),
            link_api_url=_read(env, "NR_LINK_API_URL", "").rstrip("/"),
            public_url=_read(env, "NR_PUBLIC_URL", "").rstrip("/"),
            db_path=_read(env, "NR_DB", "backend/var/nairarail.db"),
            bot_internal_token=_read(env, "NR_BOT_INTERNAL_TOKEN", ""),
            dev_mode=_bool(env, "NR_DEV_MODE", True),
            approvals_enabled=_bool(env, "NR_TELEGRAM_APPROVALS", False),
            rate_source=_read(env, "NR_RATE_SOURCE", "desk"),
            poll_timeout=_int(env, "NR_TELEGRAM_POLL_TIMEOUT", 25),
            request_timeout=_float(env, "NR_TELEGRAM_REQUEST_TIMEOUT", 40.0),
            api_timeout=_float(env, "NR_TELEGRAM_API_TIMEOUT", 10.0),
            rate_capacity=_int(env, "NR_TELEGRAM_RATE_CAPACITY", 10),
            rate_refill_seconds=_float(env, "NR_TELEGRAM_RATE_REFILL_SECONDS", 2.0),
            quote_ttl_seconds=_int(env, "NR_QUOTE_TTL_SECONDS", 45),
            connect_ttl_seconds=_int(env, "NR_LINK_CODE_TTL_SECONDS", 600),
            rate_stale_seconds=_int(env, "NR_RATE_STALE_SECONDS", 120),
            receipts_limit=_int(env, "NR_TELEGRAM_RECEIPTS_LIMIT", 5),
        )


__all__ = ["TelegramConfig", "TelegramConfigError"]
