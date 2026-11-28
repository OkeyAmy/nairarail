"""B7 integration layer: rates, redemption boundary, events, notifications.

Public surface
--------------
Rates
    :class:`RateSource`, :class:`RateQuote`, :class:`FixedRateSource`,
    :class:`JupiterRateSource`, :class:`RateUnavailable`,
    :func:`rate_source_from_env`.

Redemption
    :class:`RedemptionProvider`, :class:`DisabledProvider`,
    :class:`IssuerProvider`, :class:`BankAccount`, :class:`RedemptionQuote`,
    :class:`RedemptionOrder`, :class:`RedemptionError`,
    :func:`redemption_provider_from_env`.

Events
    :class:`Event`, :class:`EventType`, :class:`EventBus`,
    :class:`WebhookDispatcher`, :data:`EVENT_TYPES`.

Notifications
    :class:`Notifier`, :class:`LogNotifier`, :class:`WebhookNotifier`,
    :class:`TelegramNotifier`, :class:`FanoutNotifier`,
    :func:`build_notifier`, :func:`format_telegram`.
"""

from __future__ import annotations

from .events import (
    DESK_LOW_INVENTORY,
    EVENT_TYPES,
    PAYOUT_BUILT,
    PAYOUT_FAILED,
    PAYOUT_HELD,
    PAYOUT_SETTLED,
    QUOTE_CREATED,
    QUOTE_EXPIRED,
    Event,
    EventBus,
    EventType,
    Unsubscribe,
    WebhookDispatcher,
    event_payload,
    stable_event_id,
)
from .notify import (
    FanoutNotifier,
    LogNotifier,
    Notifier,
    NullNotifier,
    TelegramNotifier,
    WebhookNotifier,
    build_notifier,
    format_telegram,
    format_units,
)
from .rates import (
    MAINNET_CNGN_MINT,
    MAINNET_USDC_MINT,
    FixedRateSource,
    JupiterRateSource,
    RateQuote,
    RateSource,
    RateUnavailable,
    rate_source_from_config,
    rate_source_from_env,
)
from .redemption import (
    BankAccount,
    DisabledProvider,
    IssuerProvider,
    RedemptionError,
    RedemptionOrder,
    RedemptionProvider,
    RedemptionQuote,
    RedemptionUnavailable,
    ngn_kobo_for,
    redemption_provider_from_env,
)

__all__ = [
    # rates
    "FixedRateSource",
    "JupiterRateSource",
    "MAINNET_CNGN_MINT",
    "MAINNET_USDC_MINT",
    "RateQuote",
    "RateSource",
    "RateUnavailable",
    "rate_source_from_config",
    "rate_source_from_env",
    # redemption
    "BankAccount",
    "DisabledProvider",
    "IssuerProvider",
    "RedemptionError",
    "RedemptionOrder",
    "RedemptionProvider",
    "RedemptionQuote",
    "RedemptionUnavailable",
    "ngn_kobo_for",
    "redemption_provider_from_env",
    # events
    "DESK_LOW_INVENTORY",
    "EVENT_TYPES",
    "Event",
    "EventBus",
    "EventType",
    "PAYOUT_BUILT",
    "PAYOUT_FAILED",
    "PAYOUT_HELD",
    "PAYOUT_SETTLED",
    "QUOTE_CREATED",
    "QUOTE_EXPIRED",
    "Unsubscribe",
    "WebhookDispatcher",
    "event_payload",
    "stable_event_id",
    # notifications
    "FanoutNotifier",
    "LogNotifier",
    "Notifier",
    "NullNotifier",
    "TelegramNotifier",
    "WebhookNotifier",
    "build_notifier",
    "format_telegram",
    "format_units",
]
