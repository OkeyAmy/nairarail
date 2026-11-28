"""Fixtures for the B9 wallet link tests.

No network, no devnet: a temp SQLite file, a generated Ed25519 keypair and a
bare FastAPI app with ``backend.link.install``. The clock is a mutable object so
expiry is deterministic.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
for entry in (str(REPO_ROOT), str(HERE)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from backend.link import install  # noqa: E402
from backend.link.service import DEFAULT_TTL_SECONDS  # noqa: E402
from backend.link.store import LinkStore  # noqa: E402
from link_helpers import BOT_TOKEN, PUBLIC_URL, Clock, new_keypair  # noqa: E402


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path):
    instance = LinkStore(tmp_path / "link-test.db")
    yield instance
    instance.close()


@pytest.fixture
def keypair():
    return new_keypair()


@pytest.fixture
def app(store: LinkStore, clock: Clock) -> FastAPI:
    application = FastAPI()
    install(
        application,
        store=store,
        bot_token=BOT_TOKEN,
        public_url=PUBLIC_URL,
        ttl_seconds=DEFAULT_TTL_SECONDS,
        clock=clock,
    )
    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def bot_headers() -> dict[str, str]:
    return {"X-Bot-Token": BOT_TOKEN}
