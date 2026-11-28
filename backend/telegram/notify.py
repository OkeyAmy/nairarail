"""Payout notifications for linked Telegram chats.

``notify(event)`` takes the event dict the worker/integration bus emits, formats
the four events the product cares about, and sends them to every Telegram chat
linked to the payer wallet whose ``/settings`` notification switch is on.

    TelegramNotifier(bot, store, config).notify(event)
    notify(event, bot=bot, store=store, config=config)  # convenience

Unknown event types and events without a linked chat are ignored (returns 0).
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from . import format as fmt
from .client import BotClient, TelegramError
from .config import TelegramConfig
from .store import TelegramStore

log = logging.getLogger("nairarail.telegram.notify")

NOTIFICATION_TYPES = (
    "payout.settled",
    "payout.failed",
    "payout.held",
    "quote.expired",
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _merge(event: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten the shapes an event bus may use.

    Top-level keys win; ``data``/``payload`` and a nested ``payout`` fill gaps.
    This keeps the notifier usable while B7's event schema settles.
    """

    merged: dict[str, Any] = {}
    for key in ("payout", "quote", "data", "payload"):
        nested = _mapping(event.get(key))
        if nested:
            merged.update(nested)
    for key in ("data", "payload"):
        nested = _mapping(event.get(key))
        if nested:
            merged.update(nested)
    merged.update(event)
    payout = _mapping(event.get("payout"))
    if payout:
        merged.update(payout)
    return merged


def _first(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = data.get(key)
        if value is not None and value != "":
            return value
    return None


def notification_text(
    event: Mapping[str, Any], *, config: TelegramConfig | None = None
) -> str | None:
    """Format one event, or ``None`` when it is not a notification we send."""

    merged = _merge(event)
    kind = event_kind(event)
    if kind not in NOTIFICATION_TYPES:
        return None

    receipt_id = _first(merged, "receipt_id")
    if receipt_id is None:
        receipt = _mapping(merged.get("receipt"))
        receipt_id = receipt.get("id")
    receipt_url = _first(merged, "receipt_url")
    if not receipt_url and receipt_id and config is not None:
        receipt_url = config.receipt_url(str(receipt_id))

    if kind == "payout.settled":
        return fmt.settled_notification(merged, receipt_url=receipt_url)
    if kind == "payout.failed":
        return fmt.failed_notification(merged)
    if kind == "payout.held":
        return fmt.held_notification(merged)
    return fmt.quote_expired_notification(merged)


def payer_of(event: Mapping[str, Any]) -> str | None:
    merged = _merge(event)
    payer = _first(merged, "payer", "payer_wallet", "wallet")
    return str(payer) if payer else None


def event_kind(event: Mapping[str, Any]) -> str:
    merged = _merge(event)
    return str(_first(merged, "type", "event", "kind") or "").strip()


def payout_id_of(event: Mapping[str, Any]) -> str | None:
    merged = _merge(event)
    value = _first(merged, "payout_id", "id")
    return str(value) if value else None


class TelegramNotifier:
    def __init__(
        self, bot: BotClient, store: TelegramStore, config: TelegramConfig
    ) -> None:
        self.bot = bot
        self.store = store
        self.config = config

    def notify(self, event: Mapping[str, Any]) -> int:
        """Send to every linked chat for the payer. Returns messages sent."""

        text = notification_text(event, config=self.config)
        if text is None:
            return 0
        payer = payer_of(event)
        if not payer:
            log.debug("notification without a payer: %s", event.get("type"))
            return 0
        chats = self.store.find_by_wallet(payer)
        if not chats:
            return 0
        markup = None
        if event_kind(event) == "payout.held" and self.config.approvals_enabled:
            payout_id = payout_id_of(event)
            if payout_id:
                markup = fmt.approve_keyboard(payout_id)
        sent = 0
        for chat_id in chats:
            if not self.store.notifications_enabled(chat_id):
                continue
            try:
                self.bot.send_message(chat_id, text, reply_markup=markup)
                sent += 1
            except TelegramError as exc:
                log.warning("telegram notify to %s failed: %s", chat_id, exc)
        return sent


def notify(
    event: Mapping[str, Any],
    *,
    bot: BotClient,
    store: TelegramStore,
    config: TelegramConfig,
) -> int:
    """Module-level convenience wrapper matching ``notify(event)``."""

    return TelegramNotifier(bot, store, config).notify(event)


__all__ = [
    "NOTIFICATION_TYPES",
    "TelegramNotifier",
    "event_kind",
    "notification_text",
    "notify",
    "payer_of",
    "payout_id_of",
]
