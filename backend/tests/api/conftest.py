"""Shared fixtures for API tests: temp SQLite, fake ports, TestClient."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from fakes import (  # noqa: E402
    PAYEE_WALLET,
    PAYER,
    FakeChain,
    FakeDesk,
    dev_headers,
)

from backend.api.app import create_app  # noqa: E402
from backend.config import Config  # noqa: E402
from backend.core.store import Store  # noqa: E402


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        db=str(tmp_path / "nairarail-test.db"),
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
def desk(config: Config) -> FakeDesk:
    return FakeDesk(config)


@pytest.fixture
def chain(config: Config) -> FakeChain:
    return FakeChain(config)


@pytest.fixture
def app(config: Config, store: Store, desk: FakeDesk, chain: FakeChain):
    return create_app(
        config, store=store, desk=desk, chain=chain, mount_optional=False
    )


@pytest.fixture
def client(app):
    with TestClient(app, client=("127.0.0.1", 51234)) as test_client:
        yield test_client


@pytest.fixture
def headers() -> dict[str, str]:
    return dev_headers(PAYER)
