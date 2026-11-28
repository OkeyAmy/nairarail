"""NairaRail Telegram layer.

Raw Bot API over ``httpx``, SQLite wallet links, plain-text message
formatting, command/callback handlers, a long-polling loop and notifications.

Nothing in this package holds a key, signs a transaction or talks to the chain
directly. It is a chat front-end for the NairaRail API.
"""

from __future__ import annotations

from .bot import TelegramBot, TokenBucket
from .client import BotClient, HttpTransport, TelegramError
from .config import TelegramConfig, TelegramConfigError
from .handlers import ApiError, HttpApiClient, LinkClient, TelegramApp
from .notify import TelegramNotifier, notify
from .store import TelegramStore

__all__ = [
    "ApiError",
    "BotClient",
    "HttpApiClient",
    "HttpTransport",
    "LinkClient",
    "TelegramApp",
    "TelegramBot",
    "TelegramConfig",
    "TelegramConfigError",
    "TelegramError",
    "TelegramNotifier",
    "TelegramStore",
    "TokenBucket",
    "notify",
]
