"""Notification ports: log, webhook, Telegram.

Every sink implements::

    notify(event: Event | Mapping) -> bool

``True`` means the sink accepted the event. Delivery never raises: a webhook or
a bot that is down must not stop a payout from settling. Sinks are composable
with :class:`FanoutNotifier`, so the API/worker can log always, webhook when
``NR_WEBHOOK_URL`` is set, and let B6 register its Telegram sender without B7
depending on the bot.

The Telegram adapter deliberately calls a **provided function** rather than the
Bot API: B6 owns the client, token, polling and formatting details.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from .events import (
    Event,
    WebhookDispatcher,
    event_payload,
    resolve_maybe_awaitable,
)

log = logging.getLogger("nairarail.integrations.notify")

BASE_UNITS = 1_000_000

TelegramSend = Callable[[str, Mapping[str, Any]], Any]


def format_units(amount: int, decimals: int = 6) -> str:
    """Format integer base units without floats (``5_000_000`` → ``"5"``)."""

    if isinstance(amount, bool) or not isinstance(amount, int):
        raise TypeError("amount must be an integer")
    if decimals < 0:
        raise ValueError("decimals must be non-negative")
    sign = "-" if amount < 0 else ""
    scaled = 10**decimals
    whole, fraction = divmod(abs(amount), scaled)
    if decimals == 0:
        return f"{sign}{whole:,}"
    fraction_text = f"{fraction:0{decimals}d}".rstrip("0")
    if not fraction_text:
        return f"{sign}{whole:,}"
    return f"{sign}{whole:,}.{fraction_text}"


def _short(value: Any, head: int = 8, tail: int = 4) -> str:
    text = str(value or "")
    if len(text) <= head + tail + 1:
        return text
    return f"{text[:head]}…{text[-tail:]}"


def _amount(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return format_units(value)


def format_telegram(event: Event | Mapping[str, Any]) -> str:
    """Human-readable, plain-text message for the Telegram sink."""

    payload = event_payload(event)
    event_type = str(payload.get("type", ""))
    data = payload.get("data") or {}
    if not isinstance(data, Mapping):
        data = {}

    lines: list[str] = []
    if event_type == "payout.settled":
        lines.append("✅ Payout settled")
        usdc = _amount(data, "amount_in_usdc")
        cngn = _amount(data, "amount_out_cngn")
        if usdc and cngn:
            lines.append(f"{usdc} USDC → {cngn} cNGN")
        if isinstance(data.get("txid"), str):
            lines.append(f"tx {_short(data['txid'])}")
    elif event_type == "payout.failed":
        lines.append("❌ Payout failed")
        reason = data.get("reason") or data.get("error_code")
        if reason:
            lines.append(f"reason {reason}")
    elif event_type == "payout.held":
        lines.append("⏸ Payout held")
        reason = data.get("reason")
        if reason:
            lines.append(f"reason {reason}")
        usdc = _amount(data, "amount_in_usdc")
        if usdc:
            lines.append(f"{usdc} USDC not sent")
    elif event_type == "payout.built":
        lines.append("🧱 Payout built, awaiting signature")
        usdc = _amount(data, "amount_in_usdc")
        if usdc:
            lines.append(f"{usdc} USDC")
    elif event_type == "quote.created":
        lines.append("💱 Quote ready")
        usdc = _amount(data, "amount_in_usdc")
        cngn = _amount(data, "amount_out_cngn")
        if usdc and cngn:
            lines.append(f"{usdc} USDC → {cngn} cNGN")
        rate = data.get("rate_micro")
        if isinstance(rate, int) and not isinstance(rate, bool):
            lines.append(f"rate {format_units(rate)} NGN/USD")
    elif event_type == "quote.expired":
        lines.append("⌛ Quote expired")
        lines.append("No money moved. Re-quote to continue.")
    elif event_type == "desk.low_inventory":
        lines.append("⚠️ Desk inventory low")
        cngn = _amount(data, "cngn")
        if cngn:
            lines.append(f"{cngn} cNGN left")
    else:
        lines.append(f"🔔 {event_type or 'event'}")
        compact = json.dumps(data, sort_keys=True, default=str)
        if compact and compact != "{}":
            lines.append(compact[:300])

    for key in ("payout_id", "quote_id", "batch_id"):
        value = data.get(key)
        if isinstance(value, str) and value:
            lines.append(f"{key.replace('_', ' ')} {_short(value, 10, 6)}")
            break

    return "\n".join(lines)


@runtime_checkable
class Notifier(Protocol):
    """A notification sink."""

    name: str

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        ...


class NullNotifier:
    """Accept and drop; useful as an explicit "no notifications" choice."""

    name = "null"

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        return True


class LogNotifier:
    """Always-available structured log sink."""

    name = "log"

    def __init__(
        self, logger: logging.Logger | None = None, level: int = logging.INFO
    ) -> None:
        self._log = logger or log
        self.level = level

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        try:
            payload = event_payload(event)
            self._log.log(
                self.level,
                "event %s",
                json.dumps(payload, sort_keys=True, default=str),
            )
        except Exception:  # noqa: BLE001 - a broken event must not crash a caller
            self._log.exception("failed to log event")
            return False
        return True


class WebhookNotifier:
    """POST events to ``NR_WEBHOOK_URL`` with retry and idempotency keys."""

    name = "webhook"

    def __init__(
        self,
        url: str | None = None,
        *,
        timeout: float = 3.0,
        attempts: int = 3,
        backoff: float = 0.05,
        http_post: Callable[[str, dict[str, Any], dict[str, str], float], Any]
        | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._log = logger or log
        resolved = (url or os.environ.get("NR_WEBHOOK_URL") or "").strip()
        self.url = resolved or None
        self._dispatcher = (
            WebhookDispatcher(
                self.url,
                attempts=attempts,
                timeout=timeout,
                backoff=backoff,
                http_post=http_post,
                logger=self._log,
            )
            if self.url
            else None
        )

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        if self._dispatcher is None:
            self._log.warning("webhook notifier has no URL; event not delivered")
            return False
        try:
            return self._dispatcher.send(event)
        except Exception:  # noqa: BLE001 - notification is best effort
            self._log.exception("webhook notification failed")
            return False


class TelegramNotifier:
    """Adapter around a sender supplied by B6 (sync or async).

    ``send`` receives ``(text, event_dict)``. The adapter never imports a bot
    framework and never reads a token; it only formats and delegates.
    """

    name = "telegram"

    def __init__(
        self,
        send: TelegramSend,
        *,
        formatter: Callable[[Event | Mapping[str, Any]], str] = format_telegram,
        logger: logging.Logger | None = None,
    ) -> None:
        if not callable(send):
            raise TypeError("telegram send must be callable")
        if not callable(formatter):
            raise TypeError("telegram formatter must be callable")
        self._send = send
        self._formatter = formatter
        self._log = logger or log

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        try:
            payload = event_payload(event)
            text = self._formatter(payload)
            result = self._send(text, payload)
            resolve_maybe_awaitable(result)
        except RuntimeError as exc:
            self._log.warning("telegram send deferred: %s", exc)
            return False
        except Exception:  # noqa: BLE001 - notification is best effort
            self._log.exception("telegram notification failed")
            return False
        return True

    async def notify_async(self, event: Event | Mapping[str, Any]) -> bool:
        """Async variant for a bot that is already inside an event loop."""

        try:
            payload = event_payload(event)
            text = self._formatter(payload)
            result = self._send(text, payload)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001
            self._log.exception("telegram notification failed")
            return False
        return True


class FanoutNotifier:
    """Send one event to every registered sink; report whether all accepted."""

    name = "fanout"

    def __init__(self, *notifiers: Notifier) -> None:
        self._notifiers: list[Notifier] = []
        for notifier in notifiers:
            self.register(notifier)

    def register(self, notifier: Notifier) -> "FanoutNotifier":
        if notifier is None or not callable(getattr(notifier, "notify", None)):
            raise TypeError("notifier must expose notify(event)")
        self._notifiers.append(notifier)
        return self

    @property
    def notifiers(self) -> tuple[Notifier, ...]:
        return tuple(self._notifiers)

    def notify(self, event: Event | Mapping[str, Any]) -> bool:
        results: list[bool] = []
        for notifier in self._notifiers:
            try:
                results.append(bool(notifier.notify(event)))
            except Exception:  # noqa: BLE001 - isolate one broken sink
                log.exception("notifier %s raised", getattr(notifier, "name", "?"))
                results.append(False)
        return all(results) if results else True


def build_notifier(
    environ: Mapping[str, str] | None = None,
    *,
    logger: logging.Logger | None = None,
    telegram_send: TelegramSend | None = None,
    webhook_url: str | None = None,
    attempts: int = 3,
) -> FanoutNotifier:
    """Standard stack: log always, webhook if configured, Telegram if supplied."""

    env = os.environ if environ is None else environ
    notifier = FanoutNotifier(LogNotifier(logger))
    url = (webhook_url or env.get("NR_WEBHOOK_URL") or "").strip()
    if url:
        notifier.register(
            WebhookNotifier(url, attempts=attempts, logger=logger)
        )
    if telegram_send is not None:
        notifier.register(TelegramNotifier(telegram_send, logger=logger))
    return notifier


__all__ = [
    "FanoutNotifier",
    "LogNotifier",
    "Notifier",
    "NullNotifier",
    "TelegramNotifier",
    "TelegramSend",
    "WebhookNotifier",
    "build_notifier",
    "format_telegram",
    "format_units",
]
