"""Transcript storage: ids, ordering, payer scoping, action round-trip."""

from __future__ import annotations

import pytest

from backend.chat.store import (
    ChatMessageStore,
    ChatStoreError,
    new_conversation_id,
    valid_conversation_id,
)

from chat_support import OTHER_PAYER, PAYER


def test_new_conversation_id_is_valid_and_unique():
    first = new_conversation_id()
    second = new_conversation_id()
    assert first != second
    assert first.startswith("conv_")
    assert valid_conversation_id(first)
    assert not valid_conversation_id("nope")
    assert not valid_conversation_id("conv_")


def test_history_round_trips_action_and_orders_oldest_first(chat_store):
    cid = new_conversation_id()
    action = {"type": "quote", "payee_id": "payee_ada", "amount_usdc": "0.1"}
    chat_store.append(cid, PAYER, "user", "pay Ada 0.1")
    chat_store.append(cid, PAYER, "assistant", "Ready.", action)

    history = chat_store.history(cid, PAYER)
    assert [item.role for item in history] == ["user", "assistant"]
    assert history[0].action is None
    assert history[1].action == action
    assert history[1].to_dict()["action"]["amount_usdc"] == "0.1"
    assert all(item.created_at.endswith("Z") for item in history)


def test_history_is_scoped_by_payer(chat_store):
    cid = new_conversation_id()
    chat_store.append(cid, PAYER, "user", "hello")

    assert chat_store.history(cid, OTHER_PAYER) == []
    assert chat_store.conversation_owner(cid) == PAYER


def test_cannot_append_to_another_payers_conversation(chat_store):
    cid = new_conversation_id()
    chat_store.append(cid, PAYER, "user", "hello")
    with pytest.raises(ChatStoreError):
        chat_store.append(cid, OTHER_PAYER, "user", "intrusion")
    assert chat_store.count(cid) == 1


def test_rejects_bad_inputs(chat_store):
    cid = new_conversation_id()
    with pytest.raises(ChatStoreError):
        chat_store.append("not-a-conversation", PAYER, "user", "hi")
    with pytest.raises(ChatStoreError):
        chat_store.append(cid, PAYER, "system", "hi")
    with pytest.raises(ChatStoreError):
        chat_store.append(cid, PAYER, "user", "")
    with pytest.raises(ChatStoreError):
        chat_store.append(cid, PAYER, "user", "x", action=["not", "a", "dict"])


def test_history_limit_returns_the_newest_tail(chat_store):
    cid = new_conversation_id()
    for index in range(6):
        chat_store.append(cid, PAYER, "user", f"m{index}")

    tail = chat_store.history(cid, PAYER, limit=2)
    assert [item.content for item in tail] == ["m4", "m5"]
    assert chat_store.count(cid) == 6


def test_memory_store_works():
    store = ChatMessageStore(":memory:")
    try:
        cid = new_conversation_id()
        store.append(cid, PAYER, "user", "hi")
        assert store.count() == 1
    finally:
        store.close()
