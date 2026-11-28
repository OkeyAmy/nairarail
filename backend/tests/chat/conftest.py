"""Shared fixtures for chat tests: temp DB, fake desk, fake model."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from backend.chat import ChatService  # noqa: E402
from backend.chat.store import ChatMessageStore  # noqa: E402
from backend.config import Config  # noqa: E402
from backend.core.store import Store  # noqa: E402
from chat_support import (  # noqa: E402
    PAYEE_WALLET,
    PAYER,
    FakeDesk,
    FakeLLM,
    build_client,
)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        db=str(tmp_path / "chat-test.db"),
        rate_ngn_per_usd=1400,
        spread_bps=200,
        max_payout_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
        dev_mode=True,
        allow_dev_auth=True,
    )


@pytest.fixture
def store(config: Config):
    instance = Store(config.db)
    yield instance
    instance.close()


@pytest.fixture
def chat_store(config: Config):
    instance = ChatMessageStore(config.db)
    yield instance
    instance.close()


@pytest.fixture
def desk() -> FakeDesk:
    return FakeDesk()


@pytest.fixture
def ada(store: Store):
    return store.payees.create(
        payer=PAYER,
        name="Ada",
        wallet=PAYEE_WALLET,
        allowlisted=True,
    )


@pytest.fixture
def rule(store: Store):
    return store.rules.create(
        payer=PAYER,
        per_payout_cap_usdc=5_000_000,
        weekly_cap_usdc=20_000_000,
    )


@pytest.fixture
def service(store, chat_store, config, desk) -> ChatService:
    return ChatService(
        store,
        config,
        chat_store=chat_store,
        desk=desk,
        llm=FakeLLM(),
    )


@pytest.fixture
def client(config, store, chat_store, desk):
    with build_client(config, store, chat_store, desk, FakeLLM()) as test_client:
        yield test_client
