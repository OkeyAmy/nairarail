from __future__ import annotations

from pathlib import Path

from backend.telegram.store import TelegramStore
from telegram_support import WALLET_A, WALLET_B


def test_link_get_unlink():
    store = TelegramStore(":memory:")
    assert store.get(1) is None

    store.link(1, WALLET_A)
    assert store.get(1) == WALLET_A

    assert store.unlink(1) is True
    assert store.get(1) is None
    assert store.unlink(1) is False


def test_relink_replaces_wallet_and_clears_state():
    store = TelegramStore(":memory:")
    store.link(2, WALLET_A)
    store.set_state(2, "paused", "1")

    store.link(2, WALLET_B)

    assert store.get(2) == WALLET_B
    assert store.paused(2) is True

    store.unlink(2)
    assert store.paused(2) is False


def test_find_by_wallet_handles_several_chats():
    store = TelegramStore(":memory:")
    store.link(10, WALLET_A)
    store.link(11, WALLET_A)
    store.link(12, WALLET_B)

    assert store.find_by_wallet(WALLET_A) == [10, 11]
    assert store.find_by_wallet(WALLET_B) == [12]
    assert store.find_by_wallet("nobody") == []


def test_state_round_trip():
    store = TelegramStore(":memory:")
    assert store.get_state(3, "paused") is None
    store.set_state(3, "paused", "1")
    assert store.get_state(3, "paused") == "1"
    store.set_state(3, "paused", "0")
    assert store.paused(3) is False
    store.clear_state(3)
    assert store.get_state(3, "paused") is None


def test_update_ids_are_recorded_once():
    store = TelegramStore(":memory:")
    assert store.mark_update_seen(42) is True
    assert store.mark_update_seen(42) is False
    assert store.mark_update_seen(43) is True


def test_notification_switch_defaults_on_and_persists():
    store = TelegramStore(":memory:")
    assert store.notifications_enabled(5) is True

    assert store.toggle_notifications(5) is False
    assert store.notifications_enabled(5) is False
    assert store.toggle_notifications(5) is True
    assert store.notifications_enabled(5) is True

    store.set_notifications(5, False)
    assert store.get_state(5, "notifications") == "0"


def test_language_defaults_to_english():
    store = TelegramStore(":memory:")
    assert store.language(6) == "en"
    assert store.set_language(6, "EN") == "en"
    assert store.language(6) == "en"


def test_persists_to_a_file(tmp_path: Path):
    path = tmp_path / "nairarail.db"
    store = TelegramStore(path)
    store.link(9, WALLET_A)
    store.close()

    reopened = TelegramStore(path)
    try:
        assert reopened.get(9) == WALLET_A
    finally:
        reopened.close()


def test_link_rejects_empty_wallet():
    store = TelegramStore(":memory:")
    try:
        try:
            store.link(1, "   ")
        except ValueError:
            pass
        else:  # pragma: no cover - explicit failure message
            raise AssertionError("expected ValueError")
    finally:
        store.close()
