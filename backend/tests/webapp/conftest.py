"""Fixtures for the B12 web app tests.

Builds a throwaway FastAPI app with an API root (so the test proves the landing
replaces it), a temp config, and the real API auth routes for the signature
login test. No network, no chain.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nacl.signing import SigningKey

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.api.app import create_app  # noqa: E402
from backend.config import Config  # noqa: E402
from backend.core.auth import b58encode  # noqa: E402
from backend.core.store import Store  # noqa: E402
from backend.webapp import install  # noqa: E402


class MinimalDesk:
    """Only the balance and public rate endpoints are exercised."""

    def balances(self, wallet: str) -> dict[str, int]:
        return {"usdc": 1_000_000, "cngn": 0}

    def state(self) -> dict[str, object]:
        import time

        now = int(time.time())
        return {
            "usdc": 10_000_000,
            "cngn": 100_000_000,
            "rate_micro": 1_500_000_000,
            "rate_out_micro": 1_470_000_000,
            "rate_source": "test-feed",
            "at": now,
            "expires_at": now + 30,
            "spread_bps": 200,
            "paused": False,
        }


class MinimalChain:
    pass


@pytest.fixture
def signing_key() -> SigningKey:
    return SigningKey.generate()


@pytest.fixture
def payer(signing_key: SigningKey) -> str:
    return b58encode(bytes(signing_key.verify_key))


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(db=str(tmp_path / "webapp.db"), dev_mode=True)


def build_app(config: Config) -> FastAPI:
    app = FastAPI()

    @app.get("/")
    def api_root() -> dict[str, bool]:
        return {"ok": True}

    app.state.config = config
    install(app)
    return app


@pytest.fixture
def app(config: Config) -> FastAPI:
    return build_app(config)


@pytest.fixture
def client(app: FastAPI):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def api_app(config: Config):
    store = Store(config.db)
    app = create_app(
        config,
        store=store,
        desk=MinimalDesk(),
        chain=MinimalChain(),
        mount_optional=False,
    )
    install(app)
    with TestClient(app) as test_client:
        yield test_client
    store.close()
