"""Event bus tests: delivery, ordering, idempotency, webhook retry."""

from __future__ import annotations

import asyncio

import pytest

from backend.integrations.events import (
    EVENT_TYPES,
    Event,
    EventBus,
    EventType,
    WebhookDispatcher,
    canonical_json,
    event_payload,
    stable_event_id,
)

AT = "2026-11-28T09:00:00+00:00"


def make(event_type: str = "quote.created", data=None, key=None) -> Event:
    return Event.create(event_type, data or {}, key=key, at=AT)


# -- delivery ---------------------------------------------------------------
def test_event_bus_delivers_to_subscriber():
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(received.append)

    event = make("payout.settled", {"payout_id": "pay_1"}, key="pay_1:settled")
    assert bus.publish(event) is True

    assert received == [event]
    assert bus.delivered == 1
    assert bus.duplicates == 0


def test_event_bus_delivers_in_registration_order_and_event_order():
    bus = EventBus()
    first: list[str] = []
    second: list[str] = []

    bus.subscribe(lambda event: first.append(event.type))
    bus.subscribe(lambda event: second.append(event.type))

    for event_type in ("quote.created", "payout.built", "payout.settled"):
        bus.publish(make(event_type, {"n": event_type}))

    expected = ["quote.created", "payout.built", "payout.settled"]
    assert first == expected
    assert second == expected
    assert [event.type for event in bus.history] == expected


def test_event_bus_ignores_duplicate_id():
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(received.append)

    event = make("payout.settled", {"payout_id": "pay_1"}, key="same")

    assert bus.publish(event) is True
    assert bus.publish(event) is False

    assert len(received) == 1
    assert bus.duplicates == 1
    assert bus.delivered == 1


def test_rebuilt_event_with_same_idempotency_key_is_a_duplicate():
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(received.append)

    first = Event.create("payout.settled", {"payout_id": "pay_1"}, key="pay_1:settled")
    second = Event.create("payout.settled", {"payout_id": "pay_1"}, key="pay_1:settled")

    assert first.id == second.id
    assert bus.publish(first) is True
    assert bus.publish(second) is False
    assert len(received) == 1


def test_different_keys_produce_different_ids():
    a = Event.create("payout.settled", {}, key="a")
    b = Event.create("payout.settled", {}, key="b")
    assert a.id != b.id
    assert a.id.startswith("evt_")


def test_explicit_event_id_is_respected():
    event = Event.create("payout.failed", {}, event_id="evt_fixed", at=AT)
    assert event.id == "evt_fixed"


def test_same_event_content_without_key_collapses_within_the_same_second():
    a = Event.create("quote.created", {"quote_id": "q1"}, at=AT)
    b = Event.create("quote.created", {"quote_id": "q1"}, at=AT)
    assert a.id == b.id

    c = Event.create("quote.created", {"quote_id": "q2"}, at=AT)
    assert c.id != a.id


# -- filtering / unsubscribe ------------------------------------------------
def test_subscription_can_filter_event_types():
    bus = EventBus()
    settled: list[Event] = []
    bus.subscribe(settled.append, event_types=["payout.settled"])

    bus.publish(make("quote.created", {"n": 1}))
    bus.publish(make("payout.settled", {"n": 2}))

    assert [event.type for event in settled] == ["payout.settled"]


def test_subscription_accepts_an_enum_member():
    bus = EventBus()
    received: list[str] = []
    bus.subscribe(lambda event: received.append(event.type), event_types=EventType.PAYOUT_HELD)

    bus.publish(make("payout.held"))
    bus.publish(make("payout.settled"))

    assert received == ["payout.held"]


def test_unsubscribe_stops_delivery_and_is_idempotent():
    bus = EventBus()
    received: list[Event] = []
    handle = bus.subscribe(received.append)

    bus.publish(make("quote.created", {"n": 1}))
    handle()
    handle()
    bus.publish(make("quote.created", {"n": 2}))

    assert len(received) == 1
    assert bus.subscriber_count == 0


# -- failure isolation ------------------------------------------------------
def test_one_failing_handler_does_not_block_the_next():
    bus = EventBus()
    received: list[Event] = []

    def broken(event):
        raise ValueError("boom")

    bus.subscribe(broken)
    bus.subscribe(received.append)

    assert bus.publish(make("payout.failed")) is True
    assert len(received) == 1
    assert bus.errors == 1


# -- async ------------------------------------------------------------------
def test_async_handler_with_publish_async_keeps_order():
    bus = EventBus()
    received: list[str] = []

    async def handler(event):
        await asyncio.sleep(0)
        received.append(event.type)

    bus.subscribe(handler)

    async def run():
        await bus.publish_async(make("quote.created", {"n": 1}))
        await bus.publish_async(make("payout.settled", {"n": 2}))

    asyncio.run(run())
    assert received == ["quote.created", "payout.settled"]


def test_async_handler_with_sync_publish_runs_without_a_loop():
    bus = EventBus()
    received: list[str] = []

    async def handler(event):
        received.append(event.type)

    bus.subscribe(handler)
    assert bus.publish(make("payout.settled")) is True
    assert received == ["payout.settled"]


# -- history ----------------------------------------------------------------
def test_history_is_bounded_and_ordered():
    bus = EventBus(history_limit=2)
    for index in range(3):
        bus.publish(make("quote.created", {"index": index}))

    assert [event.data["index"] for event in bus.history] == [1, 2]


# -- value object -----------------------------------------------------------
def test_event_type_catalog_matches_the_contract():
    assert EVENT_TYPES == (
        "quote.created",
        "quote.expired",
        "payout.built",
        "payout.settled",
        "payout.failed",
        "payout.held",
        "desk.low_inventory",
    )


def test_create_rejects_unknown_event_type():
    with pytest.raises(ValueError):
        Event.create("payout.exploded", {})
    assert Event.create("payout.exploded", {}, allow_custom=True).type == (
        "payout.exploded"
    )


def test_event_round_trips_through_a_dict():
    event = make("desk.low_inventory", {"cngn": 1_000_000}, key="low-1")
    payload = event.to_dict()

    assert payload["type"] == "desk.low_inventory"
    assert payload["data"] == {"cngn": 1_000_000}
    assert Event.from_dict(payload) == event
    assert event_payload(payload) == payload


def test_event_payload_rejects_a_payload_without_a_type():
    with pytest.raises(ValueError):
        event_payload({"id": "evt_1"})


def test_stable_id_is_deterministic():
    assert stable_event_id("a", {"b": 1}) == stable_event_id("a", {"b": 1})
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'


# -- webhook ----------------------------------------------------------------
class Post:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls: list[dict] = []

    def __call__(self, url, payload, headers, timeout):
        self.calls.append({"url": url, "payload": payload, "headers": headers})
        if self.outcomes:
            outcome = self.outcomes.pop(0)
        else:
            outcome = {"ok": True, "status": 200}
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def dispatcher(post, **kwargs):
    return WebhookDispatcher(
        "https://hooks.example.test/events",
        attempts=kwargs.pop("attempts", 3),
        backoff=0,
        sleep=lambda _seconds: None,
        http_post=post,
        **kwargs,
    )


def test_webhook_retries_then_delivers_once():
    post = Post(
        [
            {"ok": False, "status": 503},
            RuntimeError("connection reset"),
            {"ok": True, "status": 200},
        ]
    )
    hook = dispatcher(post)
    event = make("payout.settled", {"payout_id": "pay_1"}, key="retry")

    assert hook.send(event) is True
    assert len(post.calls) == 3
    assert all(call["headers"]["idempotency-key"] == event.id for call in post.calls)
    assert post.calls[-1]["payload"]["type"] == "payout.settled"

    # A delivered id is not posted again.
    assert hook.send(event) is True
    assert len(post.calls) == 3


def test_webhook_gives_up_after_attempts():
    post = Post([{"ok": False, "status": 500}] * 3)
    hook = dispatcher(post)

    assert hook.send(make("payout.failed")) is False
    assert len(post.calls) == 3
    assert hook.failures == 1


def test_webhook_does_not_retry_terminal_4xx():
    post = Post([{"ok": False, "status": 400}, {"ok": True, "status": 200}])
    hook = dispatcher(post)

    assert hook.send(make("payout.held")) is False
    assert len(post.calls) == 1


def test_webhook_retries_429():
    post = Post([{"ok": False, "status": 429}, {"ok": True, "status": 200}])
    hook = dispatcher(post)

    assert hook.send(make("quote.expired")) is True
    assert len(post.calls) == 2


def test_webhook_attach_receives_bus_events():
    post = Post()
    hook = dispatcher(post)
    bus = EventBus()
    hook.attach(bus, event_types=["payout.settled"])

    bus.publish(make("quote.created", {"n": 1}))
    bus.publish(make("payout.settled", {"n": 2}))

    assert len(post.calls) == 1
    assert post.calls[0]["payload"]["type"] == "payout.settled"


def test_webhook_accepts_a_mapping_event():
    post = Post()
    hook = dispatcher(post)
    payload = make("payout.built", {"payout_id": "pay_2"}, key="m").to_dict()

    assert hook.send(payload) is True
    assert post.calls[0]["headers"]["idempotency-key"] == payload["id"]


def test_webhook_rejects_a_bad_url():
    with pytest.raises(ValueError):
        WebhookDispatcher("not-a-url")
