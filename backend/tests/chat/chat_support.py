"""Shared fakes for the chat tests.

Kept out of ``conftest.py`` so test modules can import it directly; pytest's
``--import-mode=importlib`` does not expose ``conftest`` as an importable module.
"""

from __future__ import annotations

from nacl.signing import SigningKey
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.chat import install
from backend.core.auth import b58encode


def _keypair() -> tuple[SigningKey, str]:
    key = SigningKey.generate()
    return key, b58encode(bytes(key.verify_key))


PAYER_KEY, PAYER = _keypair()
OTHER_KEY, OTHER_PAYER = _keypair()
PAYEE_KEY, PAYEE_WALLET = _keypair()
OTHER_PAYEE_KEY, OTHER_PAYEE_WALLET = _keypair()

DEV_HEADERS = {"X-Dev-Payer": PAYER}
OTHER_HEADERS = {"X-Dev-Payer": OTHER_PAYER}


class FakeDesk:
    """Only ``state()`` is exercised by chat; no quote, build or submit."""

    def __init__(
        self,
        *,
        rate_micro: int = 1_400_000_000,
        spread_bps: int = 200,
        paused: bool = False,
    ) -> None:
        self.rate_micro = rate_micro
        self.spread_bps = spread_bps
        self.paused = paused
        self.quote_calls = 0
        self.build_calls = 0
        self.submit_calls = 0

    def state(self) -> dict:
        return {
            "usdc": 1_000_000_000,
            "cngn": 1_400_000_000_000,
            "rate_micro": self.rate_micro,
            "spread_bps": self.spread_bps,
            "max_usdc": 5_000_000,
            "paused": self.paused,
            "updated_at": "2026-11-28T10:00:00Z",
        }

    def quote(self, amount_in_usdc: int):  # pragma: no cover - must not be called
        self.quote_calls += 1
        raise AssertionError("chat must never request a quote")

    def build(self, *args, **kwargs):  # pragma: no cover
        self.build_calls += 1
        raise AssertionError("chat must never build a transaction")

    def submit(self, *args, **kwargs):  # pragma: no cover
        self.submit_calls += 1
        raise AssertionError("chat must never submit a transaction")


class FakeLLM:
    """A deterministic stand-in for :class:`backend.chat.service.ChatModel`."""

    model = "fake-gemini"

    def __init__(self, payload: dict | None = None, error: Exception | None = None):
        self.payload = payload if payload is not None else {"reply": "ok", "action": None}
        self.error = error
        self.calls: list[list[dict]] = []

    def complete(self, messages):
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        return self.payload


class FakeChain:
    """The chat module never touches the chain; this keeps ``create_app`` happy."""


def build_app(config, store, chat_store, desk, llm):
    app = create_app(
        config,
        store=store,
        desk=desk,
        chain=FakeChain(),
        mount_optional=False,
    )
    install(app, chat_store=chat_store, llm=llm)
    return app


def build_client(config, store, chat_store, desk, llm) -> TestClient:
    app = build_app(config, store, chat_store, desk, llm)
    return TestClient(app, client=("127.0.0.1", 51234))
