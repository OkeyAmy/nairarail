"""Notification sink tests: log, webhook, Telegram adapter, fanout."""

from __future__ import annotations

import pytest

from backend.integrations.events import Event
from backend.integrations.notify import (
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

AT = "2026-11-28T09:00:00+00:00"


class FakeLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def log(self, level, message, *args):
        self.records.append(("LOG", message % args if args else message))

    def warning(self, message, *args):
        self.records.append(("WARNING", message % args if args else message))

    def exception(self, message, *args):
        self.records.append(("ERROR", message % args if args else message))


def settled_event(**overrides) -> Event:
    data = {
        "payout_id": "pay_1",
        "amount_in_usdc": 5_000_000,
        "amount_out_cngn": 7_000_000_000,
        "rate_micro": 1_400_000_000,
        "txid": "2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8",
    }
    data.update(overrides)
    return Event.create("payout.settled", data, key="pay_1:settled", at=AT)


# -- formatting -------------------------------------------------------------
def test_format_units_is_integer_only():
    assert format_units(0) == "0"
    assert format_units(5_000_000) == "5"
    assert format_units(7_000_000_000) == "7,000"
    assert format_units(1_400_000_000) == "1,400"
    assert format_units(1) == "0.000001"
    assert format_units(-2_500_000) == "-2.5"
    with pytest.raises(TypeError):
        format_units(1.5)


def test_format_telegram_settled_message():
    text = format_telegram(settled_event())

    assert "Payout settled" in text
    assert "5 USDC → 7,000 cNGN" in text
    assert "tx 2xCtrFx3…m7P8" in text
    assert "payout id pay_1" in text


def test_format_telegram_held_includes_reason():
    event = Event.create(
        "payout.held",
        {"amount_in_usdc": 1_000_000, "reason": "RATE_TOO_LOW"},
        key="held",
        at=AT,
    )
    text = format_telegram(event)
    assert "Payout held" in text
    assert "RATE_TOO_LOW" in text
    assert "1 USDC not sent" in text


def test_format_telegram_covers_every_contract_event():
    for event_type in (
        "quote.created",
        "quote.expired",
        "payout.built",
        "payout.failed",
        "desk.low_inventory",
    ):
        text = format_telegram(Event.create(event_type, {"reason": "x"}, at=AT))
        assert isinstance(text, str) and text


# -- log --------------------------------------------------------------------
def test_log_notifier_logs_json_and_accepts():
    logger = FakeLogger()
    notifier = LogNotifier(logger)

    assert notifier.notify(settled_event()) is True
    assert len(logger.records) == 1
    level, message = logger.records[0]
    assert level == "LOG"
    assert "payout.settled" in message
    assert '"amount_in_usdc": 5000000' in message


def test_log_notifier_never_raises_on_a_bad_value():
    logger = FakeLogger()
    assert LogNotifier(logger).notify(object()) is False
    assert logger.records[0][0] == "ERROR"


# -- webhook ----------------------------------------------------------------
def test_webhook_notifier_without_url_returns_false():
    logger = FakeLogger()
    notifier = WebhookNotifier(" ", logger=logger)  # blank disables the env fallback

    assert notifier.notify(settled_event()) is False
    assert "no URL" in logger.records[0][1]


def test_webhook_notifier_posts_the_event():
    calls = []

    def post(url, payload, headers, timeout):
        calls.append((url, payload, headers))
        return {"ok": True, "status": 200}

    notifier = WebhookNotifier(
        "https://hooks.example.test/nr", http_post=post, logger=FakeLogger()
    )
    event = settled_event()

    assert notifier.notify(event) is True
    assert len(calls) == 1
    assert calls[0][1]["type"] == "payout.settled"
    assert calls[0][2]["idempotency-key"] == event.id


def test_webhook_notifier_retries_and_never_raises():
    calls = []

    def post(url, payload, headers, timeout):
        calls.append(payload["id"])
        if len(calls) < 3:
            raise RuntimeError("down")
        return {"ok": True, "status": 200}

    notifier = WebhookNotifier(
        "https://hooks.example.test/nr",
        http_post=post,
        attempts=3,
        backoff=0,
        logger=FakeLogger(),
    )

    assert notifier.notify(settled_event()) is True
    assert len(calls) == 3


def test_webhook_notifier_survives_a_terminal_failure():
    notifier = WebhookNotifier(
        "https://hooks.example.test/nr",
        http_post=lambda *args: {"ok": False, "status": 400},
        attempts=2,
        backoff=0,
        logger=FakeLogger(),
    )
    assert notifier.notify(settled_event()) is False


# -- telegram ---------------------------------------------------------------
def test_telegram_adapter_calls_the_provided_function():
    sent: list[tuple[str, dict]] = []

    def send(text, payload):
        sent.append((text, payload))

    notifier = TelegramNotifier(send)
    assert notifier.notify(settled_event()) is True

    text, payload = sent[0]
    assert "Payout settled" in text
    assert payload["type"] == "payout.settled"


def test_telegram_adapter_supports_an_async_sender():
    sent: list[str] = []

    async def send(text, payload):
        sent.append(text)

    assert TelegramNotifier(send).notify(settled_event()) is True
    assert "Payout settled" in sent[0]


def test_telegram_adapter_never_raises():
    def send(text, payload):
        raise RuntimeError("bot offline")

    assert TelegramNotifier(send, logger=FakeLogger()).notify(settled_event()) is False


def test_telegram_notify_async_runs_inside_a_loop():
    import asyncio

    sent: list[str] = []

    async def send(text, payload):
        sent.append(text)

    notifier = TelegramNotifier(send)

    async def run():
        return await notifier.notify_async(settled_event())

    assert asyncio.run(run()) is True
    assert sent


def test_telegram_adapter_requires_a_callable():
    with pytest.raises(TypeError):
        TelegramNotifier("nope")


# -- composition ------------------------------------------------------------
class FakeSink:
    def __init__(self, name: str, ok: bool = True) -> None:
        self.name = name
        self.ok = ok
        self.seen: list[Event] = []

    def notify(self, event) -> bool:
        self.seen.append(event)
        return self.ok


def test_fanout_delivers_to_every_sink_even_when_one_fails():
    good = FakeSink("good")
    bad = FakeSink("bad", ok=False)
    fanout = FanoutNotifier(good).register(bad)

    assert fanout.notify(settled_event()) is False
    assert len(good.seen) == 1
    assert len(bad.seen) == 1


def test_fanout_isolates_a_sink_that_raises():
    class Exploding:
        name = "boom"

        def notify(self, event):
            raise RuntimeError("boom")

    good = FakeSink("good")
    fanout = FanoutNotifier(Exploding(), good)

    assert fanout.notify(settled_event()) is False
    assert len(good.seen) == 1


def test_fanout_rejects_a_non_notifier():
    with pytest.raises(TypeError):
        FanoutNotifier(object())


def test_null_notifier_accepts():
    assert NullNotifier().notify(settled_event()) is True


def test_build_notifier_defaults_to_log_only():
    notifier = build_notifier({}, logger=FakeLogger())
    assert [sink.name for sink in notifier.notifiers] == ["log"]


def test_build_notifier_registers_webhook_and_telegram():
    sent = []
    notifier = build_notifier(
        {"NR_WEBHOOK_URL": "https://hooks.example.test/nr"},
        logger=FakeLogger(),
        telegram_send=lambda text, payload: sent.append(text),
    )
    assert [sink.name for sink in notifier.notifiers] == ["log", "webhook", "telegram"]


def test_build_notifier_explicit_blank_webhook_disables_env():
    notifier = build_notifier(
        {"NR_WEBHOOK_URL": "https://hooks.example.test/nr"},
        logger=FakeLogger(),
        webhook_url=" ",
    )
    assert [sink.name for sink in notifier.notifiers] == ["log"]


def test_all_sinks_satisfy_the_notifier_protocol():
    assert isinstance(LogNotifier(FakeLogger()), Notifier)
    assert isinstance(NullNotifier(), Notifier)
    assert isinstance(WebhookNotifier(" ", logger=FakeLogger()), Notifier)
    assert isinstance(TelegramNotifier(lambda text, payload: None), Notifier)
    assert isinstance(FanoutNotifier(), Notifier)
