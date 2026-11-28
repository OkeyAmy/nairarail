from __future__ import annotations

from backend.telegram.bot import SeenUpdates, TelegramBot, TokenBucket
from backend.telegram.config import TelegramConfig
from telegram_support import (
    CHAT,
    OTHER_USER,
    USER,
    callback_update,
    make_harness,
    message_update,
)


class MonoClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def configured_bot(harness=None, *, capacity: int = 100, refill: float = 1000.0):
    harness = harness or make_harness()
    config = TelegramConfig(
        bot_token="test",
        public_url="https://nr.test",
        rate_capacity=capacity,
        rate_refill_seconds=refill,
    )
    clock = MonoClock()
    bot = TelegramBot(harness.bot, harness.app, config, clock=clock)
    return bot, harness, clock


def test_token_bucket_refills():
    clock = MonoClock()
    bucket = TokenBucket(2, 10.0, clock=clock)
    assert bucket.consume(1) is True
    assert bucket.consume(1) is True
    assert bucket.consume(1) is False
    clock.advance(10)
    assert bucket.consume(1) is True


def test_seen_updates_is_bounded():
    seen = SeenUpdates(maxlen=2)
    assert seen.add(1) is True
    assert seen.add(1) is False
    assert seen.add(2) is True
    assert seen.add(3) is True
    assert seen.add(1) is True  # evicted from the bounded set


def test_seen_updates_persist_across_a_restart():
    harness = make_harness()
    first = SeenUpdates(store=harness.store)
    assert first.add(55) is True
    assert first.add(55) is False

    restarted = SeenUpdates(store=harness.store)
    assert restarted.add(55) is False


def test_poll_once_advances_offset_and_dispatches():
    bot, harness, _ = configured_bot()
    harness.transport.updates = [
        message_update(100, "/help"),
        message_update(101, "/start"),
    ]

    offset = bot.poll_once()

    assert offset == 102
    assert len(harness.transport.sent_texts()) == 2
    payload = harness.transport.payloads("getUpdates")[-1]
    assert payload["timeout"] == 25


def test_poll_once_is_idempotent_for_replayed_updates():
    bot, harness, _ = configured_bot()
    harness.transport.updates = [message_update(200, "/help")]

    bot.poll_once()
    sent_after_first = len(harness.transport.sent_texts())
    bot.poll_once()

    assert len(harness.transport.sent_texts()) == sent_after_first
    second_poll = harness.transport.payloads("getUpdates")[-1]
    assert second_poll["offset"] == 201


def test_dispatch_ignores_a_duplicate_update_id():
    bot, harness, _ = configured_bot()
    update = message_update(7, "/help")

    assert bot.dispatch(update) is True
    assert bot.dispatch(update) is False
    assert len(harness.transport.sent_texts()) == 1


def test_rate_limit_replies_once_and_does_not_run_the_handler():
    bot, harness, clock = configured_bot(capacity=1, refill=1000.0)

    bot.dispatch(message_update(1, "/help"))
    bot.dispatch(message_update(2, "/pay 5 Ada"))

    texts = harness.transport.sent_texts()
    assert "NairaRail commands" in texts[0]
    assert "Slow down" in texts[1]
    assert not any(call[0] == "create_quote" for call in harness.api.calls)


def test_rate_limit_refills_after_the_window():
    bot, harness, clock = configured_bot(capacity=1, refill=10.0)
    bot.dispatch(message_update(1, "/help"))
    bot.dispatch(message_update(2, "/help"))
    assert "Slow down" in harness.transport.sent_texts()[-1]

    clock.advance(10)
    bot.dispatch(message_update(3, "/help"))
    assert "NairaRail commands" in harness.transport.sent_texts()[-1]


def test_throttled_callback_is_still_answered():
    bot, harness, _ = configured_bot(capacity=1, refill=1000.0)
    bot.dispatch(message_update(1, "/help"))

    bot.dispatch(callback_update(2, "cancel:q_1"))

    answers = harness.transport.payloads("answerCallbackQuery")
    assert answers and answers[-1]["text"] == "Slow down a moment."
    assert answers[-1]["show_alert"] is True


def test_register_commands_happens_once():
    bot, harness, _ = configured_bot()
    bot.poll_once(register=True)
    bot.poll_once(register=True)

    assert len(harness.transport.payloads("setMyCommands")) == 1
    commands = harness.transport.payloads("setMyCommands")[0]["commands"]
    assert any(item["command"] == "pay" for item in commands)
    assert not any(item["command"] == "link" for item in commands)


def test_handler_exceptions_are_contained():
    bot, harness, _ = configured_bot()

    def explode(update):
        raise RuntimeError("boom")

    harness.app.handle_update = explode  # type: ignore[method-assign]

    assert bot.dispatch(message_update(1, "/help")) is False


def test_second_user_has_an_independent_bucket():
    bot, harness, _ = configured_bot(capacity=1, refill=1000.0)
    bot.dispatch(message_update(1, "/help", user_id=USER, chat_id=CHAT))
    bot.dispatch(message_update(2, "/help", user_id=OTHER_USER, chat_id=OTHER_USER))

    texts = harness.transport.sent_texts()
    assert sum("NairaRail commands" in text for text in texts) == 2
    assert not any("Slow down" in text for text in texts)
