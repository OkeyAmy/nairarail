"""In-process event bus and an optional webhook dispatcher.

Event types are fixed by the backend contract (INTERFACE.md §13):

``quote.created``, ``quote.expired``, ``payout.built``, ``payout.settled``,
``payout.failed``, ``payout.held``, ``desk.low_inventory``.

Design
------
* **Idempotent ids.** :meth:`Event.create` derives a stable id from the event
  type plus a caller-supplied idempotency key (or the type, second-precision
  timestamp and payload when no key is given). Publishing the same id twice is
  ignored: the bus records a duplicate and does not deliver again.
* **Ordering.** Subscribers are called synchronously in registration order.
  ``publish_async`` preserves the same order while awaiting async handlers.
* **Failure isolation.** One failing subscriber never stops the others; the bus
  counts the error and keeps going.
* **Webhook delivery.** :class:`WebhookDispatcher` retries transient failures
  (5xx, 429, transport errors) and sends an ``Idempotency-Key`` header so a
  retry that already reached the receiver is deduplicated server-side. A
  successfully delivered id is not sent again from the same dispatcher.

Everything here is process-local. Durable delivery belongs to the worker (B3)
or the deploy layer (B8).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Callable, Iterable, Mapping

import httpx

SEVERITIES = ("info", "warning", "critical")


class EventType(StrEnum):
    QUOTE_CREATED = "quote.created"
    QUOTE_EXPIRED = "quote.expired"
    PAYOUT_BUILT = "payout.built"
    PAYOUT_SETTLED = "payout.settled"
    PAYOUT_FAILED = "payout.failed"
    PAYOUT_HELD = "payout.held"
    DESK_LOW_INVENTORY = "desk.low_inventory"


EVENT_TYPES: tuple[str, ...] = tuple(member.value for member in EventType)

QUOTE_CREATED = EventType.QUOTE_CREATED.value
QUOTE_EXPIRED = EventType.QUOTE_EXPIRED.value
PAYOUT_BUILT = EventType.PAYOUT_BUILT.value
PAYOUT_SETTLED = EventType.PAYOUT_SETTLED.value
PAYOUT_FAILED = EventType.PAYOUT_FAILED.value
PAYOUT_HELD = EventType.PAYOUT_HELD.value
DESK_LOW_INVENTORY = EventType.DESK_LOW_INVENTORY.value


def utcnow_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def stable_event_id(*parts: Any) -> str:
    """Deterministic id for an event content-tuple or an idempotency key."""

    digest = hashlib.sha256(canonical_json(parts).encode("utf-8")).hexdigest()
    return f"evt_{digest[:24]}"


def resolve_maybe_awaitable(value: Any) -> Any:
    """Run an awaitable when no loop is running; refuse to block a live loop."""

    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    raise RuntimeError(
        "an async handler was called from a live event loop; use publish_async"
    )


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    type: str
    at: str
    data: Mapping[str, Any] = field(default_factory=dict)
    severity: str = "info"
    source: str = "nairarail"

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("event id must be a non-empty string")
        if not isinstance(self.type, str) or not self.type.strip():
            raise ValueError("event type must be a non-empty string")
        if not isinstance(self.at, str) or not self.at.strip():
            raise ValueError("event at must be a non-empty ISO string")
        if not isinstance(self.data, Mapping):
            raise ValueError("event data must be a mapping")
        if self.severity not in SEVERITIES:
            object.__setattr__(self, "severity", "info")

    @classmethod
    def create(
        cls,
        event_type: str | EventType,
        data: Mapping[str, Any] | None = None,
        *,
        key: str | None = None,
        event_id: str | None = None,
        at: str | None = None,
        severity: str = "info",
        source: str = "nairarail",
        allow_custom: bool = False,
    ) -> "Event":
        """Build an event with a deterministic, idempotent id.

        ``key`` is the strongest form of idempotency: the same type and key
        always produce the same id, regardless of timestamp. Without a key the
        id hashes the type, second-precision timestamp and payload, so a
        rebuilt identical event inside the same second is treated as a
        duplicate.
        """

        event_type = str(event_type)
        if not allow_custom and event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event type: {event_type!r}")
        at = at or utcnow_iso()
        payload = dict(data or {})
        if event_id is None:
            if key is not None:
                event_id = stable_event_id(event_type, key)
            else:
                event_id = stable_event_id(event_type, at, payload)
        return cls(
            id=event_id,
            type=event_type,
            at=at,
            data=payload,
            severity=severity,
            source=source,
        )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "Event":
        """Rebuild an event from JSON (webhook body, queue row, test fixture)."""

        if not isinstance(payload, Mapping):
            raise ValueError("event payload must be a mapping")
        event_type = payload.get("type")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event payload has no type")
        data = payload.get("data") or {}
        if not isinstance(data, Mapping):
            raise ValueError("event payload data must be a mapping")
        at = payload.get("at")
        if not isinstance(at, str) or not at.strip():
            at = utcnow_iso()
        event_id = payload.get("id")
        if not isinstance(event_id, str) or not event_id.strip():
            event_id = stable_event_id(event_type, at, dict(data))
        severity = payload.get("severity")
        if severity not in SEVERITIES:
            severity = "info"
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            source = "nairarail"
        return cls(
            id=event_id,
            type=event_type,
            at=at,
            data=dict(data),
            severity=severity,
            source=source,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "at": self.at,
            "severity": self.severity,
            "source": self.source,
            "data": dict(self.data),
        }


def event_payload(value: Event | Mapping[str, Any] | Any) -> dict[str, Any]:
    """Coerce an Event, mapping or model into a JSON-ready event dict."""

    if isinstance(value, Event):
        return value.to_dict()
    if isinstance(value, Mapping):
        if "type" not in value:
            raise ValueError("event mapping has no 'type'")
        return Event.from_dict(value).to_dict()
    for attr in ("to_dict", "as_dict"):
        method = getattr(value, attr, None)
        if callable(method):
            result = method()
            if isinstance(result, Mapping):
                return event_payload(result)
    raise TypeError(f"unsupported event value: {type(value).__name__}")


Handler = Callable[[Event], Any]


class Unsubscribe:
    """Idempotent unsubscribe handle returned by :meth:`EventBus.subscribe`."""

    __slots__ = ("_bus", "subscription_id")

    def __init__(self, bus: "EventBus", subscription_id: str) -> None:
        self._bus = bus
        self.subscription_id = subscription_id

    def __call__(self) -> None:
        self._bus.unsubscribe(self.subscription_id)


@dataclass(slots=True)
class _Subscription:
    id: str
    handler: Handler
    types: frozenset[str]  # empty means every type


class EventBus:
    """Synchronous, ordered, idempotent, in-process event delivery."""

    def __init__(
        self,
        *,
        history_limit: int = 500,
        max_seen: int = 10_000,
        logger: logging.Logger | None = None,
    ) -> None:
        if history_limit <= 0:
            raise ValueError("history_limit must be greater than zero")
        if max_seen <= 0:
            raise ValueError("max_seen must be greater than zero")
        self._history_limit = int(history_limit)
        self._max_seen = int(max_seen)
        self._logger = logger or logging.getLogger("nairarail.integrations.events")
        self._lock = threading.RLock()
        self._subscriptions: list[_Subscription] = []
        self._seen: "OrderedDict[str, float]" = OrderedDict()
        self._history: deque[Event] = deque(maxlen=self._history_limit)
        self.delivered = 0
        self.duplicates = 0
        self.errors = 0

    # -- subscription ------------------------------------------------------
    def subscribe(
        self,
        handler: Handler,
        event_types: Iterable[str | EventType] | str | EventType | None = None,
    ) -> Unsubscribe:
        if not callable(handler):
            raise TypeError("handler must be callable")
        types = self._normalize_types(event_types)
        subscription_id = f"sub_{hashlib.sha256(str(id(handler)).encode()).hexdigest()[:10]}"
        with self._lock:
            # Keep ids unique even for the same handler subscribed twice.
            existing = {sub.id for sub in self._subscriptions}
            while subscription_id in existing:
                subscription_id += "_x"
            subscription = _Subscription(
                id=subscription_id, handler=handler, types=types
            )
            self._subscriptions.append(subscription)
        return Unsubscribe(self, subscription_id)

    def unsubscribe(self, subscription_id: str) -> bool:
        with self._lock:
            for index, sub in enumerate(self._subscriptions):
                if sub.id == subscription_id:
                    del self._subscriptions[index]
                    return True
        return False

    def unsubscribe_all(self) -> None:
        with self._lock:
            self._subscriptions.clear()

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    @staticmethod
    def _normalize_types(
        event_types: Iterable[str | EventType] | str | EventType | None,
    ) -> frozenset[str]:
        if event_types is None:
            return frozenset()
        if isinstance(event_types, (str, EventType)):
            return frozenset({str(event_types)})
        return frozenset(str(value) for value in event_types)

    # -- publishing --------------------------------------------------------
    @property
    def history(self) -> tuple[Event, ...]:
        with self._lock:
            return tuple(self._history)

    def history_since(self, event_id: str) -> tuple[Event, ...]:
        with self._lock:
            for index, event in enumerate(self._history):
                if event.id == event_id:
                    return tuple(list(self._history)[index + 1 :])
        return tuple(self._history)

    def publish(self, event: Event | Mapping[str, Any]) -> bool:
        """Deliver synchronously. Returns ``False`` when the id is a duplicate."""

        event = self._coerce(event)
        if not self._accept(event):
            return False
        for subscription in self._matching(event.type):
            try:
                resolve_maybe_awaitable(subscription.handler(event))
            except Exception:  # noqa: BLE001 - one bad subscriber is isolated
                self.errors += 1
                self._logger.exception(
                    "event handler failed for %s (%s)",
                    event.type,
                    subscription.id,
                )
        self.delivered += 1
        return True

    async def publish_async(self, event: Event | Mapping[str, Any]) -> bool:
        """Deliver in order, awaiting async handlers."""

        event = self._coerce(event)
        if not self._accept(event):
            return False
        for subscription in self._matching(event.type):
            try:
                result = subscription.handler(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001
                self.errors += 1
                self._logger.exception(
                    "event handler failed for %s (%s)",
                    event.type,
                    subscription.id,
                )
        self.delivered += 1
        return True

    def emit(
        self,
        event_type: str | EventType,
        data: Mapping[str, Any] | None = None,
        *,
        key: str | None = None,
        event_id: str | None = None,
        at: str | None = None,
        severity: str = "info",
        allow_custom: bool = False,
    ) -> bool:
        """Create and publish in one call."""

        return self.publish(
            Event.create(
                event_type,
                data,
                key=key,
                event_id=event_id,
                at=at,
                severity=severity,
                allow_custom=allow_custom,
            )
        )

    def _coerce(self, event: Event | Mapping[str, Any]) -> Event:
        if isinstance(event, Event):
            return event
        if isinstance(event, Mapping):
            return Event.from_dict(event)
        raise TypeError("publish expects an Event or an event mapping")

    def _accept(self, event: Event) -> bool:
        with self._lock:
            if event.id in self._seen:
                self.duplicates += 1
                return False
            self._seen[event.id] = time.time()
            while len(self._seen) > self._max_seen:
                self._seen.popitem(last=False)
            self._history.append(event)
        return True

    def _matching(self, event_type: str) -> list[_Subscription]:
        with self._lock:
            return [
                sub
                for sub in self._subscriptions
                if not sub.types or event_type in sub.types
            ]


PostHook = Callable[[str, dict[str, Any], dict[str, str], float], Any]


class WebhookDispatcher:
    """POST events to an HTTP endpoint with bounded retries.

    Retry policy: transport errors, 429 and 5xx are retried; other 4xx are
    terminal. Every attempt carries ``Idempotency-Key: <event id>`` so a retry
    that reached the receiver but whose response was lost is deduplicated
    there. A successful id is not posted again by this dispatcher.
    """

    def __init__(
        self,
        url: str,
        *,
        attempts: int = 3,
        timeout: float = 3.0,
        backoff: float = 0.05,
        http_post: PostHook | None = None,
        client: httpx.Client | None = None,
        headers: Mapping[str, str] | None = None,
        logger: logging.Logger | None = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("webhook url must be an http(s) URL")
        if attempts <= 0:
            raise ValueError("attempts must be greater than zero")
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if backoff < 0:
            raise ValueError("backoff must be non-negative")
        self.url = url
        self.attempts = int(attempts)
        self.timeout = float(timeout)
        self.backoff = float(backoff)
        self._http_post = http_post
        self._client = client
        self._headers = dict(headers or {})
        self._logger = logger or logging.getLogger(
            "nairarail.integrations.events.webhook"
        )
        self._sleep = sleep
        self.delivered_ids: set[str] = set()
        self.attempts_made = 0
        self.failures = 0

    def send(self, event: Event | Mapping[str, Any]) -> bool:
        payload = event_payload(event)
        event_id = str(payload["id"])
        if event_id in self.delivered_ids:
            return True

        headers = {
            "content-type": "application/json",
            "user-agent": "nairarail-integrations/0.1",
            "idempotency-key": event_id,
            "x-nairarail-event": str(payload.get("type", "")),
            **self._headers,
        }

        for attempt in range(1, self.attempts + 1):
            self.attempts_made += 1
            status: int | None = None
            try:
                result = self._post(payload, headers)
            except Exception as exc:  # noqa: BLE001 - retried below
                self._logger.warning(
                    "webhook attempt %s/%s for %s raised %s",
                    attempt,
                    self.attempts,
                    event_id,
                    type(exc).__name__,
                )
            else:
                ok, status = self._interpret(result)
                if ok:
                    self.delivered_ids.add(event_id)
                    return True
                if status is not None and 400 <= status < 500 and status != 429:
                    self._logger.warning(
                        "webhook rejected %s with status %s (not retried)",
                        event_id,
                        status,
                    )
                    self.failures += 1
                    return False
                self._logger.warning(
                    "webhook attempt %s/%s for %s failed (status %s)",
                    attempt,
                    self.attempts,
                    event_id,
                    status,
                )

            if attempt < self.attempts and self.backoff:
                self._sleep(self.backoff * attempt)

        self.failures += 1
        return False

    def attach(
        self,
        bus: EventBus,
        *,
        event_types: Iterable[str | EventType] | str | EventType | None = None,
    ) -> Unsubscribe:
        """Subscribe the dispatcher to a bus; delivery failures stay contained."""

        return bus.subscribe(lambda event: self.send(event), event_types=event_types)

    # -- transport ---------------------------------------------------------
    def _post(self, payload: dict[str, Any], headers: dict[str, str]) -> Any:
        if self._http_post is not None:
            return self._http_post(self.url, payload, headers, self.timeout)
        if self._client is not None:
            response = self._client.post(
                self.url, json=payload, headers=headers, timeout=self.timeout
            )
        else:
            response = httpx.post(
                self.url, json=payload, headers=headers, timeout=self.timeout
            )
        return {"ok": 200 <= response.status_code < 300, "status": response.status_code}

    @staticmethod
    def _interpret(result: Any) -> tuple[bool, int | None]:
        if isinstance(result, bool):
            return result, None
        if isinstance(result, Mapping):
            ok = bool(result.get("ok", True))
            status = result.get("status")
            if isinstance(status, bool) or not isinstance(status, int):
                status = None
            return ok, status
        if result is None:
            return True, None
        status = getattr(result, "status_code", None)
        if isinstance(status, int):
            return 200 <= status < 300, status
        return True, None


def default_webhook_url(environ: Mapping[str, str] | None = None) -> str | None:
    import os

    env = os.environ if environ is None else environ
    url = (env.get("NR_WEBHOOK_URL") or "").strip()
    return url or None


__all__ = [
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
    "SEVERITIES",
    "Unsubscribe",
    "WebhookDispatcher",
    "canonical_json",
    "default_webhook_url",
    "event_payload",
    "resolve_maybe_awaitable",
    "stable_event_id",
    "utcnow_iso",
]
