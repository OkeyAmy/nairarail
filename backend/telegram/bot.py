"""Long-polling loop, idempotency and per-user throttling.

One process, one thread: long poll, dispatch, sleep, repeat. Telegram retries
delivery, so update ids are de-duplicated. A token bucket keeps one chat from
hammering the API; a throttled callback is still answered so the client spinner
does not hang.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import Any, Callable, Mapping

from .client import BotClient, TelegramError
from .config import TelegramConfig
from .handlers import TelegramApp

log = logging.getLogger("nairarail.telegram")

BOT_COMMANDS: tuple[dict[str, str], ...] = (
    {"command": "start", "description": "Welcome and link instructions"},
    {"command": "help", "description": "All commands"},
    {"command": "connect", "description": "Open the wallet link"},
    {"command": "menu", "description": "Pay, payday, receipts, settings"},
    {"command": "rate", "description": "Current USDC to NGN desk rate"},
    {"command": "agent", "description": "Ask in your own words (quote, rules)"},
    {"command": "pay", "description": "Quote a payout: /pay 5.00 Ada"},
    {"command": "payday", "description": "Quote everyone you paid last time"},
    {"command": "vault", "description": "Mandate vault status"},
    {"command": "auto", "description": "Pay from the vault: /auto 0.10 Ada"},
    {"command": "cancel", "description": "Cancel the quote in this chat"},
    {"command": "status", "description": "Last payout status"},
    {"command": "receipt", "description": "Last receipt link"},
    {"command": "receipts", "description": "Last five receipt links"},
    {"command": "approve", "description": "Release a held payout"},
    {"command": "rules", "description": "Limits and allowlist"},
    {"command": "settings", "description": "Wallet, limits, notifications"},
    {"command": "pause", "description": "Stop this chat from paying"},
    {"command": "resume", "description": "Allow payments again"},
    {"command": "revoke", "description": "Unlink this chat"},
)


class TokenBucket:
    """Refill-at-a-fixed-rate bucket, one per Telegram user."""

    def __init__(
        self,
        capacity: int,
        refill_seconds: float,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be greater than zero")
        if refill_seconds <= 0:
            raise ValueError("refill_seconds must be greater than zero")
        self.capacity = float(capacity)
        self.refill_seconds = float(refill_seconds)
        self._clock = clock or time.monotonic
        self._buckets: dict[int, tuple[float, float]] = {}

    def consume(self, key: int) -> bool:
        now = float(self._clock())
        tokens, updated = self._buckets.get(key, (self.capacity, now))
        elapsed = max(0.0, now - updated)
        tokens = min(self.capacity, tokens + elapsed / self.refill_seconds)
        if tokens >= 1.0:
            self._buckets[key] = (tokens - 1.0, now)
            return True
        self._buckets[key] = (tokens, now)
        return False


class SeenUpdates:
    """Bounded de-duplication of Telegram ``update_id`` values.

    With a store, ids are also written to SQLite so a restart cannot replay a
    callback that already confirmed a payout.
    """

    def __init__(self, maxlen: int = 4096, store: Any | None = None) -> None:
        self.maxlen = maxlen
        self._store = store
        self._seen: OrderedDict[int, None] = OrderedDict()

    def add(self, update_id: int) -> bool:
        """Return ``True`` the first time an id is seen."""

        if self._store is not None:
            if not self._store.mark_update_seen(update_id):
                return False
        if update_id in self._seen:
            return False
        self._seen[update_id] = None
        while len(self._seen) > self.maxlen:
            self._seen.popitem(last=False)
        return True


class TelegramBot:
    def __init__(
        self,
        client: BotClient,
        app: TelegramApp,
        config: TelegramConfig,
        *,
        clock: Callable[[], float] | None = None,
        seen_limit: int = 4096,
    ) -> None:
        self.client = client
        self.app = app
        self.config = config
        self._clock = clock or time.monotonic
        self.seen = SeenUpdates(
            seen_limit, store=getattr(app, "store", None)
        )
        self.buckets = TokenBucket(
            config.rate_capacity,
            config.rate_refill_seconds,
            clock=self._clock,
        )
        self.offset: int | None = None
        self._stopped = False
        self._commands_registered = False

    # ------------------------------------------------------------- poll loop
    def register_commands(self) -> bool:
        if self._commands_registered:
            return True
        try:
            self.client.set_my_commands(BOT_COMMANDS)
            self._commands_registered = True
            return True
        except TelegramError as exc:
            log.warning("could not register bot commands: %s", exc)
            return False

    def poll_once(self, *, register: bool = False) -> int | None:
        """Fetch and dispatch one batch. Returns the next offset."""

        if register:
            self.register_commands()
        try:
            updates = self.client.get_updates(
                offset=self.offset, timeout=self.config.poll_timeout
            )
        except TelegramError as exc:
            log.warning("getUpdates failed: %s", exc)
            return self.offset
        for update in updates:
            try:
                update_id = int(update.get("update_id"))
            except (TypeError, ValueError):
                continue
            if self.offset is None or update_id + 1 > self.offset:
                self.offset = update_id + 1
            self.dispatch(update)
        return self.offset

    def run_forever(self, *, register: bool = True) -> None:
        if register:
            self.register_commands()
        log.info(
            "polling Telegram (api=%s, dev_mode=%s)",
            self.config.api_url,
            self.config.dev_mode,
        )
        while not self._stopped:
            try:
                before = self.offset
                self.poll_once()
                if before == self.offset:
                    # A fake or misconfigured transport returning instantly
                    # would otherwise spin. Long polling normally blocks.
                    time.sleep(0.5)
            except TelegramError as exc:
                delay = exc.retry_after or 2.0
                log.warning("Telegram error, retrying in %.1fs: %s", delay, exc)
                time.sleep(delay)
            except Exception:  # pragma: no cover - defensive
                log.exception("unexpected polling failure")
                time.sleep(2.0)

    def stop(self) -> None:
        self._stopped = True

    # -------------------------------------------------------------- dispatch
    def dispatch(self, update: Mapping[str, Any]) -> bool:
        raw_id = update.get("update_id")
        try:
            update_id = int(raw_id)
        except (TypeError, ValueError):
            update_id = None
        if update_id is not None and not self.seen.add(update_id):
            return False

        user_id = _user_id(update)
        if user_id is not None and not self.buckets.consume(user_id):
            self._throttle(update)
            return False

        try:
            self.app.handle_update(update)
        except Exception:
            log.exception("handler failed for update %r", update_id)
            return False
        return True

    def _throttle(self, update: Mapping[str, Any]) -> None:
        callback = update.get("callback_query")
        if isinstance(callback, Mapping):
            query_id = str(callback.get("id") or "")
            if query_id:
                try:
                    self.client.answer_callback_query(
                        query_id,
                        text="Slow down a moment.",
                        show_alert=True,
                    )
                except TelegramError:
                    pass
            return
        message = update.get("message")
        if isinstance(message, Mapping):
            chat = message.get("chat")
            chat_id = chat.get("id") if isinstance(chat, Mapping) else None
            if chat_id is not None:
                try:
                    self.client.send_message(
                        chat_id, "Slow down a moment. Try again shortly."
                    )
                except TelegramError:
                    pass


def _user_id(update: Mapping[str, Any]) -> int | None:
    for key in ("message", "callback_query"):
        item = update.get(key)
        if not isinstance(item, Mapping):
            continue
        sender = item.get("from")
        if isinstance(sender, Mapping) and sender.get("id") is not None:
            try:
                return int(sender["id"])
            except (TypeError, ValueError):
                return None
    return None


__all__ = ["BOT_COMMANDS", "SeenUpdates", "TelegramBot", "TokenBucket"]
